"""Guards the E2E script against checks lost in merges.

A deleted E2E check does not fail anything, it just stops running: the merge of
fix/restrict-stored-secrets dropped the "non-admin writes refused" check that PR #5 added, and
nothing noticed. Every check the add-on relies on prints one of these lines; add new ones here."""

import os

import pytest

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "e2e", "run_e2e.sh")

REQUIRED_CHECKS = [
    "FAIL: wrong secret not rejected",
    "FAIL: secret echoed in error message",
    "secrets hidden from non-admins: yes",
    "non-admin writes refused:       yes",
    "FAIL: creating $type input returned",
    "FAIL: enabling $type input returned",
    "duplicate throughput samples:",
    "TA errors in _internal:",
    "E2E PASSED",
]


@pytest.fixture(scope="module")
def script():
    with open(SCRIPT, encoding="utf-8") as fh:
        return fh.read()


@pytest.mark.parametrize("check", REQUIRED_CHECKS)
def test_e2e_check_present(script, check):
    assert check in script, "E2E check missing from tests/e2e/run_e2e.sh: %r" % check


def test_no_merge_conflict_markers(script):
    assert "<<<<<<<" not in script and ">>>>>>>" not in script
