"""Server-side validators for input fields, as declared in globalConfig.json.

UCC turns them into the REST handlers' field validators, so they also apply to REST calls that
bypass the UI's select boxes."""

import json
import os
import re

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

with open(os.path.join(ROOT, "globalConfig.json"), encoding="utf-8") as _fh:
    SERVICES = {s["name"]: s for s in json.load(_fh)["pages"]["inputs"]["services"]}


def _patterns(service, field):
    [entity] = [e for e in SERVICES[service]["entity"] if e["field"] == field]
    return [v["pattern"] for v in entity.get("validators", []) if v["type"] == "regex"]


@pytest.mark.parametrize("service", sorted(SERVICES))
@pytest.mark.parametrize("value,ok", [
    ("central_de3", True),
    ("a", True),
    ("a" * 50, True),
    ("a" * 51, False),
    ("1acc", False),
    ("acc/../x", False),
    ("", False),
])
def test_account_field_validator(service, value, ok):
    [pattern] = _patterns(service, "account")
    assert bool(re.match(pattern, value)) is ok


@pytest.mark.parametrize("value,ok", [
    ("WIRELESS", True), ("WIRED", True), ("LTE", True),
    ("wireless", False), ("ETHERNET", False), ("WIRELESSX", False), ("", False),
])
def test_interface_type_validator(value, ok):
    # splunktaucclib's Pattern validator uses re.match, as here.
    [pattern] = _patterns("aruba_central_ap_throughput", "interface_type")
    assert bool(re.match(pattern, value)) is ok


# ---------------------------------------------------------------- REST handler bindings
# UCC only runs a custom handler for an input whose service names it in globalConfig.json.
# An input without one silently skips every check the handler does.
import importlib  # noqa: E402

import aruba_central_checkpoint_handler as ckh  # noqa: E402


def _handler_class(service):
    module = importlib.import_module(service["restHandlerModule"])
    return getattr(module, service["restHandlerClass"])


@pytest.mark.parametrize("name", sorted(SERVICES))
def test_every_input_uses_the_account_checking_handler(name):
    service = SERVICES[name]
    assert "restHandlerModule" in service and "restHandlerClass" in service, (
        "%s has no restHandlerModule/restHandlerClass, so its account is never checked" % name)
    assert issubclass(_handler_class(service), ckh.ArubaCentralInputHandler)


@pytest.mark.parametrize("name", sorted(SERVICES))
def test_inputs_with_a_checkpoint_delete_it_on_removal(name):
    service = SERVICES[name]
    helper = importlib.import_module(service["inputHelperModule"])
    keeps_checkpoint = hasattr(helper, "get_checkpointer")
    is_checkpoint_handler = issubclass(_handler_class(service), ckh.ArubaCentralCheckpointInputHandler)
    assert is_checkpoint_handler is keeps_checkpoint
