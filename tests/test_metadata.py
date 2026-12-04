"""Checks on package/metadata/default.meta, which UCC copies into the add-on unchanged."""

import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _meta():
    """{stanza: {key: value}}; configparser rejects Splunk's app-level `[]` stanza."""
    stanzas, current = {}, None
    with open(os.path.join(ROOT, "package", "metadata", "default.meta"), encoding="utf-8") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("[") and line.endswith("]"):
                current = stanzas.setdefault(line[1:-1], {})
            else:
                key, _, value = line.partition("=")
                current[key.strip()] = value.strip()
    return stanzas


def _roles(access, verb):
    """Roles granted `verb` in an access line like 'read : [ a, b ], write : [ c ]'."""
    match = re.search(r"%s\s*:\s*\[([^\]]*)\]" % verb, access)
    assert match, access
    return {role.strip() for role in match.group(1).split(",") if role.strip()}


def test_stored_secrets_readable_by_admins_only():
    access = _meta()["passwords"]["access"]
    assert _roles(access, "read") == {"admin", "sc_admin"}
    assert _roles(access, "write") == {"admin", "sc_admin"}


def test_app_level_permissions_unchanged():
    # Same values UCC generates without a custom file: search-time props, eventtypes and tags
    # must stay exported so CIM data models see them.
    app = _meta()[""]
    assert app["export"] == "system"
    assert _roles(app["access"], "read") == {"*"}
    assert _roles(app["access"], "write") == {"admin", "sc_admin"}
