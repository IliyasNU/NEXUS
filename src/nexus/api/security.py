"""Who may talk to the API: the user, from this machine.

There is one secret, the token in the NEXUS home. Scripts send it as a bearer token. The browser
exchanges it once for a cookie that JavaScript cannot read. A web page the user happens to visit
can reach localhost too, so three more things are checked: the Host header (against DNS
rebinding), the Origin of every change, and that changes come as JSON.
"""

from __future__ import annotations

import hashlib
import hmac
from urllib.parse import urlsplit

from starlette.requests import HTTPConnection

COOKIE = "nexus_session"
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")


class Gate:
    def __init__(self, token: str, hosts: set[str]) -> None:
        self.token = token
        self.session = hmac.new(token.encode(), b"dashboard session", hashlib.sha256).hexdigest()
        self.hosts = {"localhost", "127.0.0.1", "[::1]", *hosts}

    def valid_token(self, given: str) -> bool:
        return hmac.compare_digest(given.encode(), self.token.encode())

    def refusal(self, request: HTTPConnection) -> tuple[int, str] | None:
        """Status and reason if the request has to be refused, whoever sent it."""
        if _hostname(request.headers.get("host", "")) not in self.hosts:
            return 421, "unknown host"
        if request.scope["method"] in SAFE_METHODS:
            return None
        origin = request.headers.get("origin")
        if origin and urlsplit(origin).netloc != request.headers.get("host"):
            return 403, "foreign origin"
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            return 415, "changes have to be sent as application/json"
        return None

    def knows(self, request: HTTPConnection) -> bool:
        scheme, _, given = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() == "bearer":
            return self.valid_token(given.strip())
        return hmac.compare_digest(request.cookies.get(COOKIE, "").encode(), self.session.encode())


def _hostname(host: str) -> str:
    return host.rsplit(":", 1)[0].lower() if not host.endswith("]") else host.lower()
