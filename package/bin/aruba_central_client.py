"""HTTP client for the HPE Aruba New Central (GreenLake) REST API.

No Splunk imports here so that the module can be unit tested standalone.
"""

import email.utils
import hashlib
import json
import logging
import math
import os
import random
import re
import threading
import time
import urllib.parse
from typing import Any, Callable, Dict, Iterator, Optional

import requests

from aruba_central_transport import create_session

USER_AGENT = "TA_hpe_aruba_central/1.0"
TOKEN_REFRESH_MARGIN_S = 300
MAX_RETRY_AFTER_S = 120
MAX_PAGES = 10000
PAGING_CURSOR = "cursor"
PAGING_OFFSET = "offset"
# Same variables and order as requests uses when trust_env is True.
CA_BUNDLE_ENV_VARS = ("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE")
_HOST_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_HTTPS_ORIGIN = rf"https://{_HOST_LABEL}(?:\.{_HOST_LABEL})*\.?(?::[0-9]{{1,5}})?"
_API_URL = re.compile(_HTTPS_ORIGIN + "/?")
_TOKEN_URL = re.compile(_HTTPS_ORIGIN + r"(?:/[A-Za-z0-9._~/-]*)?")
_BEARER_VALUE = re.compile(r"[!-~]+")


class ArubaCentralError(Exception):
    """Base class for all client errors."""


class ArubaCentralAuthError(ArubaCentralError):
    """Token request rejected or API returned 401 after a token refresh."""


class ArubaCentralConnectionError(ArubaCentralError):
    """DNS, TCP, TLS, proxy or timeout problem."""


class ArubaCentralEndpointError(ArubaCentralConnectionError):
    """Invalid configured API or token URL."""


class ArubaCentralApiError(ArubaCentralError):
    def __init__(self, message: str, status: Optional[int] = None, path: Optional[str] = None):
        super().__init__(message)
        self.status = status
        self.path = path


class RateLimiter:
    """Spaces requests so that at most `rate` requests per second are sent."""

    def __init__(self, rate: float, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        if rate <= 0:
            raise ValueError("rate must be > 0")
        self._interval = 1.0 / rate
        self._clock = clock
        self._sleep = sleep
        self._next = 0.0
        self._lock = threading.Lock()

    def acquire(self) -> None:
        with self._lock:
            now = self._clock()
            if now < self._next:
                self._sleep(self._next - now)
                now = self._next
            self._next = now + self._interval


class TokenStore:
    """Persistence interface for the access token. Default: in-memory only."""

    def load(self) -> Optional[Dict[str, Any]]:
        return None

    def save(self, token: Dict[str, Any]) -> None:
        pass


def _retry_after_seconds(value: Optional[str], now: float) -> Optional[float]:
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        parsed = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if parsed is None:
        return None
    return max(0.0, parsed.timestamp() - now)


def _ca_bundle_from_env() -> Optional[str]:
    """CA bundle path from REQUESTS_CA_BUNDLE or CURL_CA_BUNDLE; None if neither is set.

    Raises ArubaCentralConnectionError if the path is set but cannot be used, instead of
    letting requests fail later with an unclear TLS error or an OSError.
    """
    name = next((n for n in CA_BUNDLE_ENV_VARS if os.environ.get(n)), None)
    if name is None:
        return None
    path = os.environ[name]
    if os.path.isdir(path):  # directory prepared with c_rehash, also accepted by requests
        return path
    try:
        with open(path, "rb") as bundle:
            if bundle.read(1):
                return path
        problem = "the file is empty"
    except OSError as exc:
        problem = exc.strerror or type(exc).__name__
    raise ArubaCentralConnectionError("CA bundle %s=%s cannot be used: %s" % (name, path, problem))


def _as_int(value: Any) -> Optional[int]:
    """Integer from a JSON number or numeric string; None if absent or not numeric."""
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def parse_https_endpoint(url: str, *, token: bool) -> urllib.parse.SplitResult:
    """Validate the URL before any request sends a client secret or bearer token."""
    pattern = _TOKEN_URL if token else _API_URL
    if isinstance(url, str) and pattern.fullmatch(url):
        try:
            parsed = urllib.parse.urlsplit(url)
            if parsed.port != 0 and parsed.hostname and len(parsed.hostname.rstrip(".")) <= 253:
                return parsed
        except ValueError:
            pass
    if token:
        raise ArubaCentralEndpointError("Token URL must be an HTTPS host with an optional port and path.")
    raise ArubaCentralEndpointError("API Base URL must be an HTTPS host with an optional port.")


def _usable_bearer(value: Any) -> bool:
    """Check that the opaque token can be sent in an HTTP header."""
    return isinstance(value, str) and _BEARER_VALUE.fullmatch(value) is not None


class ArubaCentralClient:
    def __init__(
        self,
        base_url: str,
        token_url: str,
        client_id: str,
        client_secret: str,
        max_rps: float = 2,
        timeout: float = 60,
        proxies: Optional[Dict[str, str]] = None,
        token_store: Optional[TokenStore] = None,
        logger: Optional[logging.Logger] = None,
        session: Optional[requests.Session] = None,
        max_retries: int = 5,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.time,
    ):
        api_endpoint = parse_https_endpoint(base_url, token=False)
        token_endpoint = parse_https_endpoint(token_url, token=True)
        self.base_url = base_url.rstrip("/")
        self.token_url = token_url
        self._api_host = api_endpoint.hostname
        self._token_host = token_endpoint.hostname
        self._client_id = client_id
        self._client_secret = client_secret
        self._timeout = timeout
        self._token_store = token_store or TokenStore()
        self._logger = logger or logging.getLogger(__name__)
        self._session = session if session is not None else create_session()
        self._session.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})
        if proxies:
            self._session.proxies.update(proxies)
            # Keeps HTTP(S)_PROXY and NO_PROXY from overriding the configured proxy. It also
            # stops requests from reading the CA bundle variables, so they are applied below.
            self._session.trust_env = False
        # Applied with and without a proxy, so a bad path gives the same clear error in both cases.
        ca_bundle = _ca_bundle_from_env()
        if ca_bundle:
            self._session.verify = ca_bundle
            self._logger.debug("action=ca_bundle path=%s", ca_bundle)
        self._max_retries = max_retries
        self._sleep = sleep
        self._clock = clock
        self._limiter = RateLimiter(max_rps, sleep=sleep)
        self._token: Optional[Dict[str, Any]] = None
        self.request_count = 0

    # ------------------------------------------------------------------ token
    def _token_valid(self, token: Optional[Dict[str, Any]]) -> bool:
        if not isinstance(token, dict) or not _usable_bearer(token.get("access_token")):
            return False
        try:
            expires_at = float(token.get("expires_at", 0))
        except (TypeError, ValueError, OverflowError):
            return False
        return math.isfinite(expires_at) and expires_at - self._clock() > TOKEN_REFRESH_MARGIN_S

    def _fetch_token(self) -> Dict[str, Any]:
        data = {
            "grant_type": "client_credentials",
            "client_id": self._client_id,
            "client_secret": self._client_secret,
        }
        started = self._clock()
        try:
            response = self._session.post(
                self.token_url,
                data=data,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                timeout=self._timeout,
                allow_redirects=False,
            )
        except requests.exceptions.RequestException as exc:
            self._log_request("POST", self._token_host, "-", type(exc).__name__, started, 0)
            raise ArubaCentralConnectionError(
                "Token request failed: %s" % type(exc).__name__
            ) from None
        self._log_request("POST", self._token_host, "-", response.status_code, started, 0)
        if response.status_code in (400, 401, 403):
            raise ArubaCentralAuthError("Token request rejected (HTTP %s)" % response.status_code)
        if response.status_code != 200:
            raise ArubaCentralApiError(
                "Token request failed (HTTP %s)" % response.status_code,
                status=response.status_code,
            )
        try:
            payload = response.json()
            access_token = payload["access_token"]
        except (ValueError, KeyError, TypeError):
            raise ArubaCentralAuthError("Token response did not contain an access_token") from None
        if not _usable_bearer(access_token):
            raise ArubaCentralAuthError("Token response did not contain a usable access_token")
        try:
            expires_in = float(payload.get("expires_in", 7200))
        except (TypeError, ValueError, OverflowError):
            raise ArubaCentralAuthError("Token response contained an invalid expiry") from None
        if not math.isfinite(expires_in) or expires_in <= 0:
            raise ArubaCentralAuthError("Token response contained an invalid expiry")
        self._logger.info("action=token_refreshed expires_in=%d", int(expires_in))
        return {"access_token": access_token, "expires_at": self._clock() + expires_in}

    def access_token(self, force_refresh: bool = False) -> str:
        if not force_refresh:
            if self._token_valid(self._token):
                return self._token["access_token"]
            stored = None
            try:
                stored = self._token_store.load()
            except Exception as exc:  # cache problems must never stop collection
                self._logger.warning("action=token_cache_load_failed error=%s", type(exc).__name__)
            if self._token_valid(stored):
                self._token = stored
                return stored["access_token"]
        self._token = self._fetch_token()
        try:
            self._token_store.save(self._token)
        except Exception as exc:
            self._logger.warning("action=token_cache_save_failed error=%s", type(exc).__name__)
        return self._token["access_token"]

    # ---------------------------------------------------------------- request
    def _backoff(self, attempt: int) -> float:
        return min(60.0, 2.0 ** attempt) + random.uniform(0, 0.5)

    def _log_request(self, method, host, path, status, started, attempt):
        """One debug line per HTTP call. Never includes the token, the secret or the body."""
        duration_ms = int(max(0.0, self._clock() - started) * 1000)
        self._logger.debug(
            "action=request method=%s host=%s path=%s status=%s duration_ms=%d attempt=%d",
            method, host, path, status, duration_ms, attempt + 1,
        )

    def get_json(self, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        if not path.startswith("/"):
            raise ArubaCentralEndpointError("The API request path must start with a slash.")
        url = self.base_url + path
        refreshed = False
        attempt = 0
        while True:
            token = self.access_token()
            self._limiter.acquire()
            self.request_count += 1
            started = self._clock()
            try:
                response = self._session.get(
                    url,
                    params=params,
                    headers={"Authorization": "Bearer %s" % token},
                    timeout=self._timeout,
                    allow_redirects=False,
                )
            except requests.exceptions.RequestException as exc:
                self._log_request("GET", self._api_host, path, type(exc).__name__, started, attempt)
                if attempt >= self._max_retries:
                    raise ArubaCentralConnectionError(
                        "GET %s failed after %d attempts: %s" % (path, attempt + 1, type(exc).__name__)
                    ) from None
                wait = self._backoff(attempt)
                self._logger.warning("action=retry reason=%s path=%s wait_s=%.1f",
                                     type(exc).__name__, path, wait)
                self._sleep(wait)
                attempt += 1
                continue

            status = response.status_code
            self._log_request("GET", self._api_host, path, status, started, attempt)
            if status == 200:
                try:
                    return response.json()
                except ValueError:
                    raise ArubaCentralApiError("Invalid JSON from %s" % path, status, path) from None

            if status == 401 and not refreshed:
                self._logger.info("action=token_rejected path=%s", path)
                self.access_token(force_refresh=True)
                refreshed = True
                continue
            if status == 401:
                raise ArubaCentralAuthError("HTTP 401 from %s after token refresh" % path)

            if (status == 429 or status >= 500) and attempt < self._max_retries:
                wait = _retry_after_seconds(response.headers.get("Retry-After"), self._clock())
                wait = min(MAX_RETRY_AFTER_S, wait) if wait is not None else self._backoff(attempt)
                self._logger.warning("action=retry reason=http_%d path=%s wait_s=%.1f", status, path, wait)
                self._sleep(wait)
                attempt += 1
                continue

            raise ArubaCentralApiError("HTTP %d from %s" % (status, path), status, path)

    def paginate(self, path: str, params: Optional[Dict[str, Any]] = None,
                 limit: int = 100, paging: str = PAGING_CURSOR) -> Iterator[Dict[str, Any]]:
        """Yield all items of a paginated list endpoint.

        paging="cursor": response {items, count, total, next}; `next` is sent back unchanged.
        paging="offset": response {items, count, total, offset}; `offset` advances by the items received
        (not by `limit`, because the server may return fewer items than requested).
        Raise ArubaCentralApiError if the response shows the result is incomplete.
        """
        if paging not in (PAGING_CURSOR, PAGING_OFFSET):
            raise ValueError("paging must be %r or %r" % (PAGING_CURSOR, PAGING_OFFSET))
        base_params = dict(params or {})
        base_params["limit"] = limit
        cursor = None
        seen_cursors = set()
        seen_pages = set()
        received = 0
        total = None
        for _page in range(MAX_PAGES):
            page_params = dict(base_params)
            if paging == PAGING_OFFSET:
                page_params["offset"] = received
            elif cursor is not None:
                page_params["next"] = cursor
            body = self.get_json(path, page_params)
            if not isinstance(body, dict):
                raise ArubaCentralApiError("Unexpected response type from %s" % path, 200, path)
            items = body.get("items")
            if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
                raise ArubaCentralApiError("Invalid pagination items from %s" % path, 200, path)

            if body.get("total") is not None:
                total = _as_int(body["total"])
                if total is None or total < 0:
                    raise ArubaCentralApiError("Invalid pagination total from %s" % path, 200, path)
            if paging == PAGING_OFFSET and "offset" in body and _as_int(body["offset"]) != received:
                raise ArubaCentralApiError("Unexpected pagination offset from %s" % path, 200, path)

            received += len(items)
            if paging == PAGING_OFFSET:
                has_more = received < total if total is not None else bool(items)
            else:
                cursor = body.get("next")
                has_more = cursor not in (None, "")
                if has_more:
                    if isinstance(cursor, bool) or not isinstance(cursor, (str, int)):
                        raise ArubaCentralApiError("Invalid pagination cursor from %s" % path, 200, path)
                    cursor_key = str(cursor)
                    if cursor_key in seen_cursors:
                        raise ArubaCentralApiError("Repeated pagination cursor from %s" % path, 200, path)
                    seen_cursors.add(cursor_key)

            if (has_more and not items) or (not has_more and total is not None and received < total):
                raise ArubaCentralApiError("Incomplete pagination from %s" % path, 200, path)
            if items:
                # Keep only digests to detect repeated pages without retaining all records.
                digest = hashlib.sha256(json.dumps(items, sort_keys=True).encode("utf-8")).digest()
                if digest in seen_pages:
                    raise ArubaCentralApiError("Repeated pagination page from %s" % path, 200, path)
                seen_pages.add(digest)
            yield from items
            if not has_more:
                return

        raise ArubaCentralApiError("Pagination exceeded %d pages from %s" % (MAX_PAGES, path), 200, path)
