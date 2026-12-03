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
