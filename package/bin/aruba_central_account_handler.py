"""Account REST handler: validates the API client against HPE SSO and Central before saving."""

import logging
import urllib.parse

from solnlib import conf_manager, log
from solnlib.credentials import CredentialManager, CredentialNotExistException
from splunktaucclib.rest_handler.admin_external import AdminExternalHandler
from splunktaucclib.rest_handler.credentials import RestCredentials
from splunktaucclib.rest_handler.error import RestError

from aruba_central_client import (
    ArubaCentralApiError,
    ArubaCentralAuthError,
    ArubaCentralClient,
    ArubaCentralConnectionError,
    ArubaCentralEndpointError,
    parse_https_endpoint,
)
from aruba_central_common import (
    ACCOUNT_CONF,
    ADDON_NAME,
    TOKEN_REALM,
    ConfigurationError,
    apply_log_level,
    get_proxies,
)

VALIDATION_PATH = "/network-monitoring/v1/aps"
FIELDS = ("base_url", "token_url", "client_id", "client_secret")
# The stored secret is sent to the token URL and the token to the API base URL.
# Changing either one requires the secret to be entered again.
SECRET_BOUND_FIELDS = ("base_url", "token_url")
LABELS = {"base_url": "the API Base URL", "token_url": "the Token URL"}


def _is_kept(value):
    return not value or RestCredentials.is_placeholder(value)


def _host(url):
    try:
        return urllib.parse.urlparse(url or "").hostname or "-"
    except ValueError:
        return "-"


def _same_url(a, b, *, token):
    if a == b:
        return True
    try:
        left = parse_https_endpoint(a, token=token)
        right = parse_https_endpoint(b, token=token)
    except ArubaCentralEndpointError:
        return False
    # The API client discards the Base URL's trailing slash. The Token URL's
    # path is used as entered, so case and trailing slashes are significant.
    return (left.hostname, left.port) == (right.hostname, right.port) and (
        not token or (left.path or "/") == (right.path or "/"))


def merge_stored_account(submitted, stored):
    """Fill fields left empty or masked on edit from the stored account.

    Raises RestError(400) if the stored secret would be reused with a different token URL
    or API base URL. Otherwise anyone allowed to edit the account, but not to read the secret,
    could send the secret (or a token) to a host of their choice.
    """
    account = dict(submitted)
    secret_kept = _is_kept(account.get("client_secret"))
    for k, v in account.items():
        if not v or (k == "client_secret" and secret_kept):
            account[k] = stored.get(k) or ""
    if secret_kept:
        changed = [k for k in SECRET_BOUND_FIELDS
                   if not _same_url(account.get(k), stored.get(k), token=(k == "token_url"))]
        if changed:
            raise RestError(400, "Enter the client secret again when you change %s."
                            % " or ".join(LABELS[k] for k in changed))
    return account


def _logger() -> logging.Logger:
    return log.Logs().get_logger("%s_account_validation" % ADDON_NAME.lower())


def validate_account(account, proxies=None, logger=None, session=None):
    """Raise RestError(400) with a user-facing message if the account cannot read the API."""
    try:
        client = ArubaCentralClient(
            base_url=account["base_url"],
            token_url=account["token_url"],
            client_id=account["client_id"],
            client_secret=account["client_secret"],
            max_rps=1,
            timeout=30,
            proxies=proxies,
            logger=logger,
            session=session,
            max_retries=1,
            sleep=lambda _s: None,
        )
    except ArubaCentralEndpointError as exc:
        raise RestError(400, str(exc)) from None
    except ArubaCentralConnectionError as exc:  # unusable CA bundle
        raise RestError(400, "%s. Check $SPLUNK_HOME/etc/splunk-launch.conf." % exc) from None
    try:
        client.access_token()
    except ArubaCentralAuthError as exc:
        raise RestError(
            400, "Token request rejected. Check client ID, client secret and token URL. (%s)" % exc
        ) from None
    except ArubaCentralConnectionError as exc:
        raise RestError(400, "Cannot reach the token URL (DNS, proxy, TLS or timeout). (%s)" % exc) from None
    except ArubaCentralApiError as exc:
        raise RestError(400, "Token endpoint returned an error. (%s)" % exc) from None

    try:
        client.get_json(VALIDATION_PATH, {"limit": 1})
    except ArubaCentralAuthError:
        raise RestError(400, "Token accepted by SSO but rejected by the API. Check that the API Base URL "
                             "belongs to the cluster of this API client.") from None
    except ArubaCentralConnectionError as exc:
        raise RestError(400, "Cannot reach the API Base URL (DNS, proxy, TLS or timeout). (%s)" % exc) from None
    except ArubaCentralApiError as exc:
        if exc.status == 403:
            raise RestError(400, "API client has no permission for Network Monitoring (HTTP 403).") from None
        raise RestError(400, "API Base URL returned an error. (%s)" % exc) from None


class ArubaCentralAccountHandler(AdminExternalHandler):
    def __init__(self, *args, **kwargs):
        AdminExternalHandler.__init__(self, *args, **kwargs)

    def _stored_account(self):
        cfm = conf_manager.ConfManager(
            self.getSessionKey(),
            ADDON_NAME,
            realm="__REST_CREDENTIAL__#%s#configs/conf-%s" % (ADDON_NAME, ACCOUNT_CONF),
        )
        try:
            return cfm.get_conf(ACCOUNT_CONF).get(self.callerArgs.id) or {}
        except Exception:
            return {}

    def _audit(self, account, secret_entered):
        """Fields shared by the audit lines. Hostnames only, never the secret."""
        return "account=%s user=%s token_host=%s api_host=%s secret=%s" % (
            self.callerArgs.id, getattr(self, "userName", None) or "unknown",
            _host(account.get("token_url")), _host(account.get("base_url")),
            "new" if secret_entered else "kept",
        )

    def _validate(self, editing):
        logger = _logger()
        apply_log_level(logger, self.getSessionKey())
        account = {k: self.payload.get(k) or "" for k in FIELDS}
        secret_entered = not _is_kept(account["client_secret"])
        if editing and (not secret_entered or not all(account.values())):
            try:
                account = merge_stored_account(account, self._stored_account())
            except RestError:
                logger.warning("action=account_change_rejected reason=secret_required %s",
                               self._audit(account, secret_entered))
                raise
        missing = [k for k, v in account.items() if not v or (k == "client_secret" and _is_kept(v))]
        if missing:
            raise RestError(400, "Missing required field(s): %s" % ", ".join(missing))
        # Logged before validation, so a save that sends the secret somewhere and then
        # fails still leaves a trace.
        logger.info("action=account_validation mode=%s %s",
                    "edit" if editing else "create", self._audit(account, secret_entered))
        try:
            proxies = get_proxies(logger, self.getSessionKey())
        except ConfigurationError as exc:
            raise RestError(400, str(exc)) from None
        validate_account(account, proxies=proxies, logger=logger)

    def _drop_cached_token(self):
        try:
            CredentialManager(self.getSessionKey(), ADDON_NAME, realm=TOKEN_REALM).delete_password(
                self.callerArgs.id)
        except CredentialNotExistException:
            return
        except Exception as exc:
            _logger().warning("action=token_cache_cleanup_failed account=%r error=%s",
                              self.callerArgs.id, type(exc).__name__)

    def handleList(self, confInfo):
        AdminExternalHandler.handleList(self, confInfo)

    def handleCreate(self, confInfo):
        self._validate(editing=False)
        AdminExternalHandler.handleCreate(self, confInfo)
        self._drop_cached_token()

    def handleEdit(self, confInfo):
        # Only a pure enable/disable toggle skips validation. A request that also changes
        # connection fields must not bypass the checks by adding `disabled`.
        updates_account = self.payload.get("disabled") is None
        if updates_account or any(self.payload.get(k) for k in FIELDS):
            self._validate(editing=True)
        # UCC retains an omitted secret, but treats an explicitly empty one as a deletion.
        if self.payload.get("client_secret") == "":
            self.payload.pop("client_secret")
        AdminExternalHandler.handleEdit(self, confInfo)
        # UCC handles the presence of `disabled` as a toggle without updating fields.
        if updates_account:
            self._drop_cached_token()

    def handleRemove(self, confInfo):
        AdminExternalHandler.handleRemove(self, confInfo)
        self._drop_cached_token()
