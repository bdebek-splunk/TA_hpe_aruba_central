"""Checks for the packaged backports and the Aruba session's response policy."""

import base64
import csv
import hashlib
import importlib.metadata
from pathlib import Path
import shutil
import sys
from unittest.mock import Mock

import pytest
from requests import Request
from requests.exceptions import ContentDecodingError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from additional_packaging import _patch_urllib3
from aruba_central_transport import create_session


def test_backports_update_the_pinned_wheel_record(tmp_path):
    distro = importlib.metadata.distribution("urllib3")
    # CI installs the pristine pinned wheel, which is what UCC starts with.
    lib = tmp_path / "lib"
    response = lib / "urllib3/response.py"
    record = lib / "urllib3-1.26.20.dist-info/RECORD"
    for dest in (response, record):
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(distro.locate_file(dest.relative_to(lib)), dest)

    _patch_urllib3(str(tmp_path))
    _patch_urllib3(str(tmp_path))  # A repeated post-build call is harmless.
    body = response.read_bytes()
    assert b"max_decode_links = 5" in body
    assert body.count(b"readline(_MAX_CHUNK_LINE_LENGTH + 1)") == 2
    digest = base64.urlsafe_b64encode(hashlib.sha256(body).digest()).decode().rstrip("=")
    with record.open(newline="", encoding="utf-8") as handle:
        assert ["urllib3/response.py", "sha256=" + digest, str(len(body))] in list(csv.reader(handle))


@pytest.mark.parametrize("encoding", ["", "identity"])
def test_aruba_session_accepts_uncompressed_responses(encoding):
    with create_session() as session:
        assert session.headers["Accept-Encoding"] == "identity"
        request = Request("GET", "https://central.example").prepare()
        raw = Mock(headers={"Content-Encoding": encoding}, status=200, _original_response=None)
        response = session.get_adapter(request.url).build_response(request, raw)
        assert response.status_code == 200
        raw.close.assert_not_called()


def test_aruba_session_rejects_compressed_responses_before_reading():
    with create_session() as session:
        request = Request("GET", "https://central.example").prepare()
        raw = Mock(headers={"Content-Encoding": "gzip"})
        with pytest.raises(ContentDecodingError, match="unsupported content encoding"):
            session.get_adapter(request.url).build_response(request, raw)
        raw.read.assert_not_called()
        raw.close.assert_called_once()
        raw.release_conn.assert_called_once()
