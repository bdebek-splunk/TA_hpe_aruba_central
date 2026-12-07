import re

import pytest
import requests

from aruba_central_client import (
    ArubaCentralApiError,
    ArubaCentralAuthError,
    ArubaCentralConnectionError,
    RateLimiter,
    TokenStore,
    _retry_after_seconds,
)
from conftest import FakeResponse, FakeSession, load_fixture, token_ok


class MemoryStore(TokenStore):
    def __init__(self, token=None):
        self.token = token
        self.saved = []

    def load(self):
        return self.token

    def save(self, token):
        self.saved.append(token)
        self.token = token


def test_token_request_is_form_encoded_client_credentials(make_client):
    session = FakeSession([token_ok()], [FakeResponse(200, {"items": []})])
    make_client(session).get_json("/network-monitoring/v1/aps", {"limit": 1})
    post = session.posts[0]
    assert post["url"] == "https://sso.common.cloud.hpe.com/as/token.oauth2"
    assert post["data"] == {"grant_type": "client_credentials", "client_id": "cid", "client_secret": "secret"}
    assert post["headers"]["Content-Type"] == "application/x-www-form-urlencoded"
    assert session.gets[0]["headers"]["Authorization"] == "Bearer tok-1"
    assert session.gets[0]["url"] == "https://de3.api.central.arubanetworks.com/network-monitoring/v1/aps"


def test_token_is_cached_in_memory_and_store(make_client):
    store = MemoryStore()
    session = FakeSession([token_ok()], [FakeResponse(200, {}), FakeResponse(200, {})])
    client = make_client(session, token_store=store, clock=lambda: 1000.0)
    client.get_json("/a")
    client.get_json("/b")
    assert len(session.posts) == 1
    assert store.saved[0]["access_token"] == "tok-1"
    assert store.saved[0]["expires_at"] == pytest.approx(1000.0 + 7199)


def test_valid_stored_token_is_reused(make_client):
    store = MemoryStore({"access_token": "cached", "expires_at": 10_000})
    session = FakeSession([], [FakeResponse(200, {})])
    make_client(session, token_store=store, clock=lambda: 1000.0).get_json("/a")
    assert session.posts == []
    assert session.gets[0]["headers"]["Authorization"] == "Bearer cached"


def test_stored_token_close_to_expiry_is_refreshed(make_client):
    store = MemoryStore({"access_token": "old", "expires_at": 1100})
    session = FakeSession([token_ok("new")], [FakeResponse(200, {})])
    make_client(session, token_store=store, clock=lambda: 1000.0).get_json("/a")
    assert len(session.posts) == 1
    assert session.gets[0]["headers"]["Authorization"] == "Bearer new"


def test_broken_token_store_does_not_stop_collection(make_client):
    class Broken(TokenStore):
        def load(self):
            raise RuntimeError("kv down")

        def save(self, token):
            raise RuntimeError("kv down")

    session = FakeSession([token_ok()], [FakeResponse(200, {"ok": 1})])
    assert make_client(session, token_store=Broken()).get_json("/a") == {"ok": 1}


def test_token_rejected_raises_auth_error(make_client):
    session = FakeSession([FakeResponse(401, {"error": "invalid_client", "error_description": "bad secret"})])
    with pytest.raises(ArubaCentralAuthError, match="bad secret"):
        make_client(session).get_json("/a")


def test_token_without_access_token_raises(make_client):
    session = FakeSession([FakeResponse(200, {"foo": "bar"})])
    with pytest.raises(ArubaCentralAuthError):
        make_client(session).get_json("/a")


def test_token_connection_error(make_client):
    session = FakeSession([requests.exceptions.ConnectTimeout("x")])
    with pytest.raises(ArubaCentralConnectionError):
        make_client(session).get_json("/a")


def test_401_refreshes_token_once(make_client):
    session = FakeSession([token_ok("t1"), token_ok("t2")],
                          [FakeResponse(401, {"message": "expired"}), FakeResponse(200, {"ok": 1})])
    assert make_client(session).get_json("/a") == {"ok": 1}
    assert [g["headers"]["Authorization"] for g in session.gets] == ["Bearer t1", "Bearer t2"]


def test_second_401_raises_auth_error(make_client):
    session = FakeSession([token_ok("t1"), token_ok("t2")],
                          [FakeResponse(401, {}), FakeResponse(401, {"message": "nope"})])
    with pytest.raises(ArubaCentralAuthError):
        make_client(session).get_json("/a")


def test_429_honours_retry_after(make_client):
    sleeps = []
    session = FakeSession([token_ok()], [FakeResponse(429, {}, headers={"Retry-After": "7"}),
                                         FakeResponse(200, {"ok": 1})])
    client = make_client(session, sleep=sleeps.append)
    assert client.get_json("/a") == {"ok": 1}
    assert 7 in sleeps


def test_429_retry_after_is_capped(make_client):
    sleeps = []
    session = FakeSession([token_ok()], [FakeResponse(429, {}, headers={"Retry-After": "9999"}),
                                         FakeResponse(200, {})])
    make_client(session, sleep=sleeps.append).get_json("/a")
    assert max(sleeps) == 120


def test_5xx_retried_then_api_error(make_client):
    session = FakeSession([token_ok()], [FakeResponse(503, {"message": "down"})] * 3)
    with pytest.raises(ArubaCentralApiError) as err:
        make_client(session, max_retries=2).get_json("/a")
    assert err.value.status == 503
    assert len(session.gets) == 3


def test_connection_error_retried_then_raised(make_client):
    session = FakeSession([token_ok()], [requests.exceptions.ConnectionError("x")] * 2)
    with pytest.raises(ArubaCentralConnectionError):
        make_client(session, max_retries=1).get_json("/a")


def test_4xx_not_retried(make_client):
    session = FakeSession([token_ok()], [FakeResponse(400, {"message": "site-id is required"})])
    with pytest.raises(ArubaCentralApiError, match="site-id is required") as err:
        make_client(session).get_json("/a")
    assert err.value.status == 400
    assert len(session.gets) == 1


def test_invalid_json_raises(make_client):
    session = FakeSession([token_ok()], [FakeResponse(200, None, text="<html>")])
    with pytest.raises(ArubaCentralApiError):
        make_client(session).get_json("/a")


def test_paginate_follows_next_cursor_with_documented_shape(make_client):
    page1 = load_fixture("aps_documented.json")
    page2 = {"items": [{"serialNumber": "AP2"}], "count": 1, "total": 2, "next": None}
    session = FakeSession([token_ok()], [FakeResponse(200, page1), FakeResponse(200, page2)])
    items = list(make_client(session).paginate("/network-monitoring/v1/aps", {"filter": "x"}, limit=1000))
    assert [i["serialNumber"] for i in items] == ["AP00000001", "AP2"]
    assert session.gets[0]["params"] == {"filter": "x", "limit": 1000}
    assert session.gets[1]["params"] == {"filter": "x", "limit": 1000, "next": "2"}


def test_paginate_rejects_repeated_cursor_before_yielding_that_page(make_client):
    pages = [{"items": [{"a": 1}], "next": "5"}, {"items": [{"a": 2}], "next": 5}]
    session = FakeSession([token_ok()], [FakeResponse(200, page) for page in pages])
    items = make_client(session).paginate("/x")
    assert next(items) == {"a": 1}
    with pytest.raises(ArubaCentralApiError, match="Repeated pagination cursor"):
        next(items)
    assert len(session.gets) == 2


def test_paginate_stops_on_empty_last_page(make_client):
    session = FakeSession([token_ok()], [FakeResponse(200, {"items": [], "next": None, "total": 0})])
    assert list(make_client(session).paginate("/x")) == []


SITES = [{"id": str(i), "siteName": "site-%d" % i} for i in range(250)]


def offset_page(items, offset, size, total=True):
    """Documented sites-health shape: {items, count, total, offset}, no `next`."""
    page = items[offset:offset + size]
    body = {"items": page, "count": len(page), "offset": offset}
    if total:
        body["total"] = len(items)
    return FakeResponse(200, body)


def test_paginate_offset_walks_all_pages(make_client):
    pages = [offset_page(SITES, o, 100) for o in (0, 100, 200)]
    session = FakeSession([token_ok()], pages)
    items = list(make_client(session).paginate("/network-monitoring/v1/sites-health", limit=100,
                                               paging="offset"))
    assert items == SITES
    assert [g["params"] for g in session.gets] == [
        {"limit": 100, "offset": 0}, {"limit": 100, "offset": 100}, {"limit": 100, "offset": 200}]


def test_paginate_offset_stops_at_total_without_extra_request(make_client):
    sites = SITES[:200]
    session = FakeSession([token_ok()], [offset_page(sites, 0, 100), offset_page(sites, 100, 100)])
    assert len(list(make_client(session).paginate("/s", limit=100, paging="offset"))) == 200
    assert len(session.gets) == 2


def test_paginate_offset_advances_by_items_received_not_limit(make_client):
    """Server caps the page at 50 although 100 were requested: nothing may be skipped."""
    sites = SITES[:120]
    pages = [offset_page(sites, o, 50) for o in (0, 50, 100)]
    session = FakeSession([token_ok()], pages)
    assert list(make_client(session).paginate("/s", limit=100, paging="offset")) == sites
    assert [g["params"]["offset"] for g in session.gets] == [0, 50, 100]


def test_paginate_offset_without_total_stops_on_empty_page(make_client):
    sites = SITES[:150]
    pages = [offset_page(sites, o, 100, total=False) for o in (0, 100, 150)]
    session = FakeSession([token_ok()], pages)
    assert list(make_client(session).paginate("/s", limit=100, paging="offset")) == sites
    assert [get["params"]["offset"] for get in session.gets] == [0, 100, 150]


def test_paginate_offset_rejects_a_response_with_the_wrong_offset(make_client):
    same_page = offset_page(SITES, 0, 100)
    session = FakeSession([token_ok()], [same_page] * 3)
    items = make_client(session).paginate("/s", limit=100, paging="offset")
    assert [next(items) for _ in range(100)] == SITES[:100]
    with pytest.raises(ArubaCentralApiError, match="Unexpected pagination offset"):
        next(items)
    assert len(session.gets) == 2


def test_paginate_rejects_unknown_paging_style(make_client):
    with pytest.raises(ValueError):
        list(make_client(FakeSession([token_ok()])).paginate("/s", paging="page"))


def test_proxies_disable_env_proxies(make_client):
    session = FakeSession()
    make_client(session, proxies={"https": "http://p:3128"})
    assert session.proxies == {"https": "http://p:3128"}
    assert session.trust_env is False


PROXY = {"https": "http://p:3128"}
API_URL = "https://de3.api.central.arubanetworks.com/network-monitoring/v1/aps"


@pytest.fixture
def ca_file(tmp_path):
    path = tmp_path / "corp-ca.pem"
    path.write_text("-----BEGIN CERTIFICATE-----\n")
    return str(path)


def _effective_verify(client):
    """What requests itself would use for verify on a real request."""
    return client._session.merge_environment_settings(API_URL, {}, None, None, None)["verify"]


@pytest.mark.parametrize("proxies", [PROXY, None], ids=["proxy", "no_proxy"])
def test_requests_ca_bundle_is_used(make_client, monkeypatch, ca_file, proxies):
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", ca_file)
    client = make_client(requests.Session(), proxies=proxies)
    assert _effective_verify(client) == ca_file


def test_curl_ca_bundle_used_when_requests_ca_bundle_empty(make_client, monkeypatch, ca_file):
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", "")
    monkeypatch.setenv("CURL_CA_BUNDLE", ca_file)
    assert _effective_verify(make_client(requests.Session(), proxies=PROXY)) == ca_file


def test_requests_ca_bundle_wins_over_curl(make_client, monkeypatch, ca_file, tmp_path):
    other = tmp_path / "other.pem"
    other.write_text("x")
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", ca_file)
    monkeypatch.setenv("CURL_CA_BUNDLE", str(other))
    assert make_client(FakeSession(), proxies=PROXY)._session.verify == ca_file


def test_ca_bundle_directory_is_accepted(make_client, monkeypatch, tmp_path):
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(tmp_path))
    assert make_client(FakeSession(), proxies=PROXY)._session.verify == str(tmp_path)


def test_no_ca_bundle_keeps_default_verification(make_client):
    assert _effective_verify(make_client(requests.Session(), proxies=PROXY)) is True


@pytest.mark.parametrize("content,reason", [(None, "No such file"), ("", "the file is empty")],
                         ids=["missing", "empty"])
def test_unusable_ca_bundle_raises_clear_error(make_client, monkeypatch, tmp_path, content, reason):
    path = tmp_path / "ca.pem"
    if content is not None:
        path.write_text(content)
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(path))
    expected = "REQUESTS_CA_BUNDLE=%s cannot be used: %s" % (path, reason)
    with pytest.raises(ArubaCentralConnectionError, match=re.escape(expected)):
        make_client(FakeSession(), proxies=PROXY)


def test_ca_bundle_path_logged_at_debug(make_client, monkeypatch, ca_file, caplog):
    import logging

    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", ca_file)
    make_client(FakeSession(), proxies=PROXY)
    assert "action=ca_bundle path=%s" % ca_file in caplog.text


def test_rate_limiter_spaces_requests():
    now = [0.0]
    slept = []

    def sleep(s):
        slept.append(s)
        now[0] += s

    limiter = RateLimiter(2, clock=lambda: now[0], sleep=sleep)
    for _ in range(3):
        limiter.acquire()
    assert slept == [pytest.approx(0.5), pytest.approx(0.5)]


def test_retry_after_parsing():
    assert _retry_after_seconds("5", 0) == 5
    assert _retry_after_seconds(None, 0) is None
    assert _retry_after_seconds("garbage", 0) is None
    assert _retry_after_seconds("Thu, 01 Jan 1970 00:00:10 GMT", 0) == pytest.approx(10)


def test_request_line_is_debug_only(make_client, caplog):
    import logging

    logger = logging.getLogger("aruba_request_level")
    logger.propagate = True
    session = FakeSession([token_ok("SUPERTOKEN")], [FakeResponse(200, {"items": []})])
    logger.setLevel(logging.DEBUG)
    caplog.set_level(logging.DEBUG)
    make_client(session, logger=logger).get_json("/network-monitoring/v1/aps", {"limit": 1})
    assert ("action=request method=GET host=de3.api.central.arubanetworks.com "
            "path=/network-monitoring/v1/aps status=200") in caplog.text
    assert ("action=request method=POST host=sso.common.cloud.hpe.com "
            "path=/as/token.oauth2 status=200") in caplog.text
    assert "SUPERTOKEN" not in caplog.text
    assert "secret" not in caplog.text

    caplog.clear()
    logger.setLevel(logging.INFO)
    session2 = FakeSession([token_ok("SUPERTOKEN")], [FakeResponse(200, {"items": []})])
    make_client(session2, logger=logger).get_json("/network-monitoring/v1/aps")
    assert "action=request" not in caplog.text
    assert "action=token_refreshed" in caplog.text


def test_warning_level_hides_info_request_lines(make_client, caplog):
    import logging

    logger = logging.getLogger("aruba_request_warning")
    logger.setLevel(logging.WARNING)
    caplog.set_level(logging.DEBUG)
    session = FakeSession([token_ok()], [FakeResponse(429, {}, {"Retry-After": "1"}), FakeResponse(200, {})])
    make_client(session, logger=logger).get_json("/a")
    assert "action=request" not in caplog.text
    assert "action=token_refreshed" not in caplog.text
    assert "action=retry reason=http_429" in caplog.text


def test_secret_and_token_not_logged(make_client, caplog):
    import logging

    caplog.set_level(logging.DEBUG)
    session = FakeSession([token_ok("SUPERTOKEN")], [FakeResponse(401, {}), FakeResponse(200, {})])
    session.token_responses.append(token_ok("SUPERTOKEN2"))
    make_client(session).get_json("/a")
    assert "SUPERTOKEN" not in caplog.text
    assert "secret" not in caplog.text


def test_request_line_never_logs_url_credentials(fake_session_cls, caplog):
    import logging

    from aruba_central_client import ArubaCentralClient

    logger = logging.getLogger("aruba_request_userinfo")
    logger.setLevel(logging.DEBUG)
    caplog.set_level(logging.DEBUG)
    session = fake_session_cls([token_ok()], [FakeResponse(200, {"items": []})])
    ArubaCentralClient(
        base_url="https://u:pw@api.example.com:8443",
        token_url="https://u:pw@sso.example.com/as/token.oauth2",
        client_id="cid", client_secret="secret", max_rps=10, logger=logger,
        session=session, sleep=lambda _s: None,
    ).get_json("/x")
    assert "host=api.example.com path=/x" in caplog.text
    assert "host=sso.example.com path=/as/token.oauth2" in caplog.text
    assert "pw" not in caplog.text
