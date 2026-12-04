"""Checks on globalConfig.json that UCC turns into restmap.conf and the REST handlers."""

import json
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(scope="module")
def global_config():
    with open(os.path.join(ROOT, "globalConfig.json"), encoding="utf-8") as fh:
        return json.load(fh)


@pytest.mark.parametrize("page", ["configuration", "inputs"])
def test_write_methods_require_admin_all_objects(global_config, page):
    # Splunk enforces capabilities only on the [admin:...] stanzas UCC generates from this
    # setting; without it any logged-in user reaches the handlers, and the account handler
    # makes outbound requests before the ACL-checked write.
    capabilities = global_config["pages"][page].get("capabilities")
    assert capabilities == {
        "post": "admin_all_objects",
        "put": "admin_all_objects",
        "delete": "admin_all_objects",
    }
