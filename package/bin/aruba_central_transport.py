"""Keep the Aruba response body out of the vendored decompressor."""

import requests
from requests.adapters import HTTPAdapter
from requests.exceptions import ContentDecodingError


class IdentityResponseAdapter(HTTPAdapter):
    def build_response(self, req, resp):
        # Requests reads bodies after this hook, including on redirects. Check the
        # headers here because setting Accept-Encoding alone cannot enforce it.
        encoding = resp.headers.get("Content-Encoding", "").strip().lower()
        if encoding not in ("", "identity"):
            resp.close()
            resp.release_conn()
            raise ContentDecodingError("Aruba endpoint returned unsupported content encoding")
        return super().build_response(req, resp)


def create_session():
    session = requests.Session()
    session.headers["Accept-Encoding"] = "identity"
    session.mount("https://", IdentityResponseAdapter())
    session.mount("http://", IdentityResponseAdapter())
    return session
