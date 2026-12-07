from types import SimpleNamespace

import pytest

import aruba_central_ap_throughput_helper as throughput
import aruba_central_checkpoint_handler as checkpoint
import aruba_central_client as api
import aruba_central_health_helper as health
from conftest import FakeResponse, FakeSession, token_ok
from test_inputs import FakeCheckpointer, FakeClient, events_of, make_ctx


@pytest.mark.parametrize(("body", "error"), [
    ({"message": "Unexpected envelope"}, "Invalid pagination items"),
    ({"items": {"id": "1"}}, "Invalid pagination items"),
    ({"items": ["1"]}, "Invalid pagination items"),
    ({"items": [{"id": "1"}], "next": {"cursor": "2"}}, "Invalid pagination cursor"),
    ({"items": [], "next": "2"}, "Incomplete pagination"),
    ({"items": [{"id": "1"}], "total": 5}, "Incomplete pagination"),
])
def test_paginate_rejects_incomplete_or_invalid_responses(make_client, body, error):
    client = make_client(FakeSession([token_ok()], [FakeResponse(200, body)]))
    with pytest.raises(api.ArubaCentralApiError, match=error):
        list(client.paginate("/x"))


def test_paginate_rejects_repeated_page_with_distinct_cursor(make_client):
    first = {"items": [{"id": "1", "extra": 2}], "next": "2"}
    second = {"items": [{"extra": 2, "id": "1"}], "next": None}
    session = FakeSession([token_ok()], [FakeResponse(200, first), FakeResponse(200, second)])
    items = make_client(session).paginate("/x")
    assert next(items) == first["items"][0]
    with pytest.raises(api.ArubaCentralApiError, match="Repeated pagination page"):
        next(items)


def test_paginate_reports_page_cap_as_incomplete(make_client, monkeypatch):
    monkeypatch.setattr(api, "MAX_PAGES", 1)
    client = make_client(FakeSession([token_ok()], [FakeResponse(200, {"items": [{"id": "1"}], "next": "2"})]))
    with pytest.raises(api.ArubaCentralApiError, match="Pagination exceeded"):
        list(client.paginate("/x"))


def test_incomplete_alert_poll_keeps_previous_checkpoint(make_client, monkeypatch):
    key = "aruba_central_health_h1"
    old_state = {"alert_hashes": [health.alert_fingerprint({"id": "previous"})], "updated": 1}
    store = FakeCheckpointer({key: old_state})
    monkeypatch.setattr(health, "get_checkpointer", lambda _session_key: store)
    pages = [{"items": [{"id": "new"}], "next": "2", "total": 3}, {"items": [{"id": "other"}]}]
    session = FakeSession([token_ok()], [FakeResponse(200, page) for page in pages])
    ctx = make_ctx(make_client(session), name="aruba_central_health://h1")

    health.collect_alerts(ctx)

    assert store.get(key) == old_state
    assert store.updates == 0
    assert events_of(ctx) == []
    assert ctx.errors == 1


@pytest.mark.parametrize(("status", "expected_calls"), [(400, 4), (404, 4), (403, 3), (429, 1), (503, 3)])
def test_throughput_only_aborts_for_systemic_errors(monkeypatch, status, expected_calls):
    checkpoint_store = FakeCheckpointer()
    monkeypatch.setattr(throughput, "get_checkpointer", lambda _session_key: checkpoint_store)
    aps = [{"serialNumber": f"S{i}"} for i in range(4)]
    failure_paths = [throughput.TREND_PATH % ap["serialNumber"] for ap in aps[:3]]
    bodies = {path: api.ArubaCentralApiError(f"HTTP {status}", status, path) for path in failure_paths}
    bodies[throughput.TREND_PATH % "S3"] = {
        "graph": {"keys": ["tx"], "samples": [{"timestamp": "2026-11-12T08:00:00Z", "data": [1]}]},
    }
    client = FakeClient({throughput.AP_PATH: aps}, bodies)
    ctx = make_ctx(client, name="aruba_central_ap_throughput://t1")

    throughput.collect(ctx)

    assert len([call for call in client.calls if call[0] == "get"]) == expected_calls
    assert len(events_of(ctx)) == (1 if expected_calls == 4 else 0)


def test_failed_input_removal_keeps_checkpoint(monkeypatch):
    key = "aruba_central_ap_throughput_t1"
    store = FakeCheckpointer({key: {"last_sample": 1}})
    monkeypatch.setattr(checkpoint, "get_checkpointer", lambda _session_key: store)

    def fail_removal(_handler, _conf):
        raise RuntimeError("Cannot remove input")

    monkeypatch.setattr(checkpoint.AdminExternalHandler, "handleRemove", fail_removal)
    handler_cls = checkpoint.ArubaCentralCheckpointInputHandler
    handler = handler_cls.__new__(handler_cls)
    handler.handler = SimpleNamespace(get_endpoint=lambda: SimpleNamespace(input_type="aruba_central_ap_throughput"))
    handler.callerArgs = SimpleNamespace(id="t1")
    handler.getSessionKey = lambda: "session"

    with pytest.raises(RuntimeError, match="Cannot remove input"):
        handler.handleRemove(None)

    assert store.get(key) == {"last_sample": 1}
