import json
import logging

import pytest

import aruba_central_common as common
from conftest import FakeResponse, FakeSession, token_ok
from solnlib.credentials import CredentialNotExistException


class FakeCredentialManager:
    store = {}

    def __init__(self, session_key, app, realm=None, owner="nobody"):
        self.realm = realm

    def get_password(self, user):
        try:
            return self.store[(self.realm, user)]
        except KeyError:
            raise CredentialNotExistException("missing") from None

    def set_password(self, user, password):
        self.store[(self.realm, user)] = password

    def delete_password(self, user):
        self.store.pop((self.realm, user), None)


@pytest.fixture(autouse=True)
def fake_credentials(monkeypatch):
    FakeCredentialManager.store = {}
    monkeypatch.setattr(common, "CredentialManager", FakeCredentialManager)
    return FakeCredentialManager


def test_token_store_roundtrip_and_fingerprint():
    store = common.SplunkTokenStore("sk", "acc", "fp1")
    assert store.load() is None
    store.save({"access_token": "t", "expires_at": 1})
    raw = json.loads(FakeCredentialManager.store[(common.TOKEN_REALM, "acc")])
    assert raw["fingerprint"] == "fp1"
    assert store.load()["access_token"] == "t"
    assert common.SplunkTokenStore("sk", "acc", "other").load() is None


class FakeConf:
    def __init__(self, stanzas):
        self.stanzas = stanzas

    def get(self, name):
        if name not in self.stanzas:
            raise KeyError(name)
        return self.stanzas[name]


class FakeConfManager:
    stanzas = {}

    def __init__(self, *args, **kwargs):
        self.realm = kwargs.get("realm")

    def get_conf(self, name):
        return FakeConf(self.stanzas)


ACCOUNT = {
    "base_url": "https://de3.api.central.arubanetworks.com",
    "token_url": "https://sso.common.cloud.hpe.com/as/token.oauth2",
    "client_id": "cid",
    "client_secret": "secret",
    "max_rps": "3",
}


def test_get_account_and_missing(monkeypatch):
    FakeConfManager.stanzas = {"acc": dict(ACCOUNT), "bad": {"base_url": "x"}}
    monkeypatch.setattr(common.conf_manager, "ConfManager", FakeConfManager)
    assert common.get_account("sk", "acc")["client_id"] == "cid"
    with pytest.raises(common.ConfigurationError, match="no token_url"):
        common.get_account("sk", "bad")
    with pytest.raises(common.ConfigurationError, match="not found"):
        common.get_account("sk", "nope")


def test_build_client_uses_account(monkeypatch):
    FakeConfManager.stanzas = {"acc": dict(ACCOUNT)}
    monkeypatch.setattr(common.conf_manager, "ConfManager", FakeConfManager)
    monkeypatch.setattr(common, "get_proxies", lambda logger, sk: None)
    client = common.build_client("sk", "acc", logging.getLogger("t"))
    assert client.base_url == ACCOUNT["base_url"]
    assert client.token_url == ACCOUNT["token_url"]


@pytest.mark.parametrize("error", [
    common.conf_manager.ConfManagerException("private proxy configuration"),
    common.conf_manager.ConfStanzaNotExistException("private proxy credential"),
])
def test_proxy_read_failure_stops_collection(monkeypatch, caplog, error):
    def boom(*a, **k):
        raise error

    monkeypatch.setattr(common.conf_manager, "get_proxy_dict", boom)
    monkeypatch.setattr(common, "get_account", lambda *a: ACCOUNT)
    monkeypatch.setattr(common, "ArubaCentralClient", lambda **k: pytest.fail("constructed Aruba client"))
    with pytest.raises(common.ConfigurationError, match="Cannot read proxy settings") as caught:
        common.build_client("sk", "acc", logging.getLogger("t"))
    assert "private proxy" not in str(caught.value)
    assert "private proxy" not in caplog.text
    assert "action=proxy_settings_read_failed" in caplog.text


@pytest.mark.parametrize("enabled,expected", [
    ("", None),  # Default shipped by UCC before the proxy is configured.
    ("0", None),
    ("1", {"http": "http://p.corp:8080", "https": "http://p.corp:8080"}),
])
def test_readable_proxy_settings(monkeypatch, enabled, expected):
    monkeypatch.setattr(common.conf_manager, "get_proxy_dict",
                        lambda *a, **k: {"proxy_enabled": enabled, "proxy_url": "p.corp", "proxy_port": "8080"})
    assert common.get_proxies(logging.getLogger("t"), "sk") == expected


def test_invalid_proxy_enabled_setting_stops_collection(monkeypatch):
    monkeypatch.setattr(common.conf_manager, "get_proxy_dict", lambda *a: {"proxy_enabled": "ture"})
    with pytest.raises(common.ConfigurationError, match="Invalid proxy enabled setting"):
        common.get_proxies(logging.getLogger("t"), "sk")


class FakeInputs:
    def __init__(self, inputs):
        self.inputs = inputs
        self.metadata = {"session_key": "sk"}


def test_run_inputs_runs_collect_and_isolates_errors(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    logger_names = []

    def fake_logger(name):
        logger_names.append(name)
        return logging.getLogger("t_" + name)

    monkeypatch.setattr(common, "logger_for_input", fake_logger)
    monkeypatch.setattr(common.conf_manager, "get_log_level", lambda **k: "INFO")

    class C:
        base_url = "https://de3.api.central.arubanetworks.com"
        request_count = 3

    monkeypatch.setattr(common, "build_client", lambda sk, acc, logger: C())
    seen = []

    def collect(ctx):
        seen.append((ctx.input_type, ctx.name, ctx.host))
        if ctx.name == "boom":
            raise RuntimeError("bad")

    inputs = FakeInputs({
        "aruba_central_wireless://ok": {"account": "acc", "index": "aruba"},
        "aruba_central_wireless://boom": {"account": "acc"},
        "aruba_central_wireless://noacc": {},
    })
    common.run_inputs(inputs, None, collect)
    assert ("aruba_central_wireless", "ok", "de3.api.central.arubanetworks.com") in seen
    assert len(seen) == 2
    assert logger_names == ["wireless_ok", "wireless_boom", "wireless_noacc"]
    assert 'exc_l="Unexpected Error"' in caplog.text and "RuntimeError: bad" in caplog.text
    assert 'exc_l="Configuration Error"' in caplog.text
    assert "action=run_summary" in caplog.text and "api_requests=3" in caplog.text
    assert "action=log_level level=INFO" in caplog.text


@pytest.mark.parametrize("level, summary, warning", [
    ("DEBUG", True, True),
    ("INFO", True, True),
    ("WARNING", False, True),
    ("ERROR", False, False),
])
def test_log_level_filters_summary_and_warnings(monkeypatch, caplog, level, summary, warning):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(common, "logger_for_input", lambda name: logging.getLogger("lvl_" + name))
    monkeypatch.setattr(common.conf_manager, "get_log_level", lambda **k: level)

    class C:
        base_url = "https://de3.api.central.arubanetworks.com"
        request_count = 1

    monkeypatch.setattr(common, "build_client", lambda sk, acc, logger: C())

    def collect(ctx):
        ctx.logger.warning("action=sample_warning")
        ctx.logger.error("action=sample_error")

    common.run_inputs(FakeInputs({"aruba_central_wireless://w": {"account": "acc"}}), None, collect)
    assert ("action=log_level level=%s" % level in caplog.text) is True
    assert ("action=run_summary" in caplog.text) is summary
    assert ("action=sample_warning" in caplog.text) is warning
    assert "action=sample_error" in caplog.text


# ---------------------------------------------------------------- handlers
import aruba_central_account_handler as acct  # noqa: E402
import aruba_central_checkpoint_handler as ckh  # noqa: E402
from splunktaucclib.rest_handler.error import RestError  # noqa: E402


class Args:
    def __init__(self, id_):
        self.id = id_


def _bare_account_handler(payload, stored=None):
    h = acct.ArubaCentralAccountHandler.__new__(acct.ArubaCentralAccountHandler)
    h.payload = payload
    h.callerArgs = Args("acc")
    h.getSessionKey = lambda: "sk"
    h._stored_account = lambda: stored or {}
    return h


@pytest.fixture
def captured_validation(monkeypatch):
    captured = {}
    monkeypatch.setattr(acct, "_logger", lambda: logging.getLogger("t"))
    monkeypatch.setattr(acct, "apply_log_level", lambda logger, sk: None)
    monkeypatch.setattr(acct, "get_proxies", lambda logger, sk: None)
    monkeypatch.setattr(acct, "validate_account", lambda account, **k: captured.update(account))
    return captured


def test_account_validation_reports_proxy_error_before_network(captured_validation, monkeypatch):
    def boom(*a, **k):
        raise common.ConfigurationError("Cannot read proxy settings. Check Configuration > Proxy.")

    monkeypatch.setattr(acct, "get_proxies", boom)
    with pytest.raises(RestError, match="Cannot read proxy settings"):
        _bare_account_handler(ACCOUNT)._validate(editing=False)
    assert captured_validation == {}


@pytest.mark.parametrize("mask", ["******", "********"])
def test_edit_with_placeholder_uses_stored_secret(captured_validation, mask):
    payload = dict(ACCOUNT, client_secret=mask)
    _bare_account_handler(payload, stored=dict(ACCOUNT, client_secret="real"))._validate(editing=True)
    assert captured_validation["client_secret"] == "real"


@pytest.mark.parametrize("field,label", [
    ("token_url", "Token URL"),
    ("base_url", "API Base URL"),
])
@pytest.mark.parametrize("kept_secret", ["******", "********", ""])
def test_edit_changing_url_requires_secret(captured_validation, field, label, kept_secret):
    payload = dict(ACCOUNT, client_secret=kept_secret, **{field: "https://attacker.example.com/x"})
    handler = _bare_account_handler(payload, stored=dict(ACCOUNT, client_secret="real"))
    with pytest.raises(RestError, match="Enter the client secret again when you change the %s" % label):
        handler._validate(editing=True)
    assert captured_validation == {}


def test_edit_changing_both_urls_names_both(captured_validation):
    payload = dict(ACCOUNT, client_secret="******", base_url="https://a.example.com",
                   token_url="https://b.example.com/token")
    with pytest.raises(RestError, match="API Base URL or the Token URL"):
        _bare_account_handler(payload, stored=dict(ACCOUNT, client_secret="real"))._validate(editing=True)


def test_edit_changing_url_with_new_secret_is_validated(captured_validation):
    payload = dict(ACCOUNT, client_secret="new", token_url="https://other.example.com/token")
    _bare_account_handler(payload, stored=dict(ACCOUNT, client_secret="real"))._validate(editing=True)
    assert captured_validation["client_secret"] == "new"
    assert captured_validation["token_url"] == "https://other.example.com/token"


def test_edit_url_cosmetic_difference_keeps_secret(captured_validation):
    uppercase_host = "https://" + ACCOUNT["base_url"].split("://", 1)[1].upper()
    payload = dict(ACCOUNT, client_secret="******", base_url=uppercase_host + "/")
    _bare_account_handler(payload, stored=dict(ACCOUNT, client_secret="real"))._validate(editing=True)
    assert captured_validation["client_secret"] == "real"


@pytest.mark.parametrize("path", ["/Token", "/token/"])
def test_edit_token_path_change_requires_secret(captured_validation, path):
    host = "https://sso.example.com"
    payload = dict(ACCOUNT, client_secret="********", token_url=host + path)
    stored = dict(ACCOUNT, client_secret="real", token_url=host + "/token")
    with pytest.raises(RestError, match="Enter the client secret again"):
        _bare_account_handler(payload, stored=stored)._validate(editing=True)
    assert not captured_validation


def test_edit_omitted_urls_are_taken_from_stored(captured_validation):
    payload = {"client_id": ACCOUNT["client_id"], "client_secret": "******"}
    _bare_account_handler(payload, stored=dict(ACCOUNT, client_secret="real"))._validate(editing=True)
    assert captured_validation["base_url"] == ACCOUNT["base_url"]
    assert captured_validation["token_url"] == ACCOUNT["token_url"]
    assert captured_validation["client_secret"] == "real"


def test_validation_writes_audit_line(captured_validation, caplog):
    caplog.set_level(logging.INFO, logger="t")
    h = _bare_account_handler(dict(ACCOUNT, client_secret="******"), stored=dict(ACCOUNT, client_secret="real"))
    h.userName = "alice"
    h._validate(editing=True)
    assert ("action=account_validation mode=edit account=acc user=alice "
            "token_host=sso.common.cloud.hpe.com api_host=de3.api.central.arubanetworks.com "
            "secret=kept") in caplog.text
    assert "real" not in caplog.text


def test_create_audit_line_marks_new_secret(captured_validation, caplog):
    caplog.set_level(logging.INFO, logger="t")
    _bare_account_handler(dict(ACCOUNT))._validate(editing=False)
    assert "action=account_validation mode=create account=acc user=unknown" in caplog.text
    assert "secret=new" in caplog.text
    assert ACCOUNT["client_secret"] not in caplog.text.replace("secret=", "")


def test_rejected_url_change_is_logged_as_warning(captured_validation, caplog):
    caplog.set_level(logging.INFO, logger="t")
    payload = dict(ACCOUNT, client_secret="******", token_url="https://evil.example.com/token")
    h = _bare_account_handler(payload, stored=dict(ACCOUNT, client_secret="real"))
    h.userName = "mallory"
    with pytest.raises(RestError):
        h._validate(editing=True)
    [record] = [r for r in caplog.records if "account_change_rejected" in r.getMessage()]
    assert record.levelno == logging.WARNING
    assert "user=mallory token_host=evil.example.com api_host=" in record.getMessage()
    assert record.getMessage().endswith("secret=kept")
    assert "account_validation" not in caplog.text
    assert "real" not in caplog.text


@pytest.mark.parametrize("url,host", [
    ("https://u:pw@sso.example.com:8443/t", "sso.example.com"),
    ("", "-"),
    ("https://[broken", "-"),
])
def test_host_helper(url, host):
    assert acct._host(url) == host


def _edit_handler(monkeypatch, payload):
    calls = []
    h = _bare_account_handler(payload, stored=dict(ACCOUNT, client_secret="real"))
    h._validate = lambda editing: calls.append("validate")
    h._drop_cached_token = lambda: calls.append("drop_token")
    monkeypatch.setattr(acct.AdminExternalHandler, "handleEdit", lambda self, conf: calls.append("save"))
    h.handleEdit(None)
    return calls


def test_enable_disable_toggle_skips_validation(monkeypatch):
    assert _edit_handler(monkeypatch, {"disabled": "1"}) == ["save"]


def test_toggle_with_connection_fields_is_validated(monkeypatch):
    payload = {"disabled": "0", "token_url": "https://attacker.example.com/token"}
    assert _edit_handler(monkeypatch, payload) == ["validate", "save"]


def test_regular_edit_is_validated(monkeypatch):
    assert _edit_handler(monkeypatch, dict(ACCOUNT)) == ["validate", "save", "drop_token"]


@pytest.mark.parametrize("method", ["handleCreate", "handleEdit", "handleRemove"])
@pytest.mark.parametrize("success", [True, False])
def test_token_cleanup_runs_only_after_successful_account_write(monkeypatch, method, success):
    calls = []
    h = _bare_account_handler(dict(ACCOUNT))
    h._validate = lambda editing: None
    h._drop_cached_token = lambda: calls.append("drop_token")

    def persist(self, conf):
        calls.append("write")
        if not success:
            raise RestError(500, "write failed")

    monkeypatch.setattr(acct.AdminExternalHandler, method, persist)
    if success:
        getattr(h, method)(None)
        assert calls == ["write", "drop_token"]
    else:
        with pytest.raises(RestError, match="write failed"):
            getattr(h, method)(None)
        assert calls == ["write"]


def test_empty_secret_is_omitted_when_keeping_stored_secret(monkeypatch, captured_validation):
    h = _bare_account_handler({"client_secret": ""}, stored=dict(ACCOUNT, client_secret="real"))
    h._drop_cached_token = lambda: None
    saved = {}
    monkeypatch.setattr(acct.AdminExternalHandler, "handleEdit", lambda self, conf: saved.update(self.payload))
    h.handleEdit(None)
    assert captured_validation["client_secret"] == "real"
    assert "client_secret" not in saved


@pytest.mark.parametrize("value", ["", "******", "********"])
def test_create_requires_new_secret(captured_validation, value):
    with pytest.raises(RestError, match="client_secret"):
        _bare_account_handler(dict(ACCOUNT, client_secret=value))._validate(editing=False)


def test_drop_cached_token(monkeypatch):
    monkeypatch.setattr(acct, "CredentialManager", FakeCredentialManager)
    FakeCredentialManager.store[(acct.TOKEN_REALM, "acc")] = "x"
    _bare_account_handler({})._drop_cached_token()
    assert FakeCredentialManager.store == {}


@pytest.mark.parametrize("error_type,logs_warning", [
    (acct.CredentialNotExistException, False),
    (RuntimeError, True),
])
def test_token_cleanup_errors_do_not_expose_details(monkeypatch, caplog, error_type, logs_warning):
    class FailingCredentialManager(FakeCredentialManager):
        def delete_password(self, user):
            raise error_type("private failure detail")

    monkeypatch.setattr(acct, "_logger", lambda: logging.getLogger("t"))
    monkeypatch.setattr(acct, "CredentialManager", FailingCredentialManager)
    _bare_account_handler({})._drop_cached_token()
    assert ("action=token_cache_cleanup_failed" in caplog.text) is logs_warning
    assert "private failure detail" not in caplog.text


@pytest.mark.parametrize("field", ["base_url", "token_url", "client_id", "client_secret"])
def test_prior_config_token_is_not_reused_when_cleanup_fails_or_old_poll_finishes_late(field):
    previous = common.SplunkTokenStore("sk", "acc", common.token_fingerprint(ACCOUNT))
    updated_account = dict(ACCOUNT, **{field: ACCOUNT[field] + "-changed"})
    current = common.SplunkTokenStore("sk", "acc", common.token_fingerprint(updated_account))
    current_token = {"access_token": "new", "expires_at": 3}
    previous.save({"access_token": "old", "expires_at": 1})
    assert current.load() is None
    current.save(current_token)
    assert current.load()["access_token"] == "new"
    previous.save({"access_token": "old-renewed", "expires_at": 2})
    assert current.load() is None
    assert ACCOUNT["client_secret"] not in FakeCredentialManager.store[(common.TOKEN_REALM, "acc")]


@pytest.mark.parametrize("change", [{"access_token": "old"}, {"expires_at": 999}, {"binding": None}])
def test_interleaved_or_legacy_token_record_is_not_reused(change):
    cache_key = (common.TOKEN_REALM, "acc")
    store = common.SplunkTokenStore("sk", "acc", common.token_fingerprint(ACCOUNT))
    store.save({"access_token": "new", "expires_at": 3})
    record = json.loads(FakeCredentialManager.store[cache_key])
    FakeCredentialManager.store[cache_key] = json.dumps(dict(record, **change))
    assert store.load() is None


def test_validate_account_end_to_end_with_fake_session():
    session = FakeSession([token_ok()], [FakeResponse(200, {"items": []})])
    acct.validate_account(ACCOUNT, session=session)


def test_validate_account_reports_unusable_ca_bundle(monkeypatch, tmp_path):
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(tmp_path / "missing.pem"))
    session = FakeSession([token_ok()], [FakeResponse(200, {"items": []})])
    with pytest.raises(RestError, match="REQUESTS_CA_BUNDLE=.*missing.pem cannot be used.*splunk-launch.conf"):
        acct.validate_account(ACCOUNT, proxies={"https": "http://p:3128"}, session=session)
    assert session.posts == []


def test_checkpoint_handler_deletes_key(monkeypatch):
    deleted = []

    class Ck:
        def delete(self, key):
            deleted.append(key)

    monkeypatch.setattr(ckh, "get_checkpointer", lambda sk: Ck())
    monkeypatch.setattr(ckh.AdminExternalHandler, "handleRemove", lambda self, conf: None)

    class Endpoint:
        input_type = "aruba_central_ap_throughput"

    class H:
        def get_endpoint(self):
            return Endpoint()

    h = ckh.ArubaCentralCheckpointInputHandler.__new__(ckh.ArubaCentralCheckpointInputHandler)
    h.handler = H()
    h.callerArgs = Args("t1")
    h.getSessionKey = lambda: "sk"
    h.handleRemove(None)
    assert deleted == ["aruba_central_ap_throughput_t1"]


class _AccountConf:
    def __init__(self, names):
        self.names = names

    def stanza_exist(self, name):
        return name in self.names

    def get(self, name):
        # get() decrypts the stanza, which needs the account realm and read access to the secret.
        raise AssertionError("the account check must not read the stanza")


def _input_handler(monkeypatch, payload, accounts=("acc",), handler_cls=None):
    handler_cls = handler_cls or ckh.ArubaCentralInputHandler
    calls = []

    class Cfm:
        def __init__(self, session_key, app):
            assert (session_key, app) == ("sk", ckh.ADDON_NAME)

        def get_conf(self, name):
            assert name == ckh.ACCOUNT_CONF
            return _AccountConf(accounts)

    monkeypatch.setattr(ckh.conf_manager, "ConfManager", Cfm)
    monkeypatch.setattr(ckh.AdminExternalHandler, "handleCreate", lambda self, conf: calls.append("create"))
    monkeypatch.setattr(ckh.AdminExternalHandler, "handleEdit", lambda self, conf: calls.append("edit"))
    h = handler_cls.__new__(handler_cls)
    h.payload = payload
    h.getSessionKey = lambda: "sk"
    return h, calls


HANDLER_CLASSES = [ckh.ArubaCentralInputHandler, ckh.ArubaCentralCheckpointInputHandler]


@pytest.mark.parametrize("handler_cls", HANDLER_CLASSES)
@pytest.mark.parametrize("action", ["handleCreate", "handleEdit"])
def test_input_with_unknown_account_is_refused(monkeypatch, action, handler_cls):
    h, calls = _input_handler(monkeypatch, {"account": "nope", "interval": "60"}, handler_cls=handler_cls)
    with pytest.raises(RestError, match="Account 'nope' does not exist"):
        getattr(h, action)(None)
    assert calls == []


@pytest.mark.parametrize("handler_cls", HANDLER_CLASSES)
@pytest.mark.parametrize("action,expected", [("handleCreate", "create"), ("handleEdit", "edit")])
def test_input_with_existing_account_is_saved(monkeypatch, action, expected, handler_cls):
    h, calls = _input_handler(monkeypatch, {"account": "acc", "interval": "60"}, handler_cls=handler_cls)
    getattr(h, action)(None)
    assert calls == [expected]


def test_input_toggle_without_account_skips_check(monkeypatch):
    h, calls = _input_handler(monkeypatch, {"disabled": "1"}, accounts=())
    h.handleEdit(None)
    assert calls == ["edit"]


def test_input_with_missing_account_conf_is_refused(monkeypatch):
    h, calls = _input_handler(monkeypatch, {"account": "acc"})

    class NoConf:
        def __init__(self, *a):
            pass

        def get_conf(self, name):
            raise ckh.conf_manager.ConfManagerException("Config file: x does not exist.")

    monkeypatch.setattr(ckh.conf_manager, "ConfManager", NoConf)
    with pytest.raises(RestError, match="does not exist"):
        h.handleCreate(None)
    assert calls == []
