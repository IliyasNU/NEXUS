"""Who may talk to the API: the user, from this machine.

Every /api/ request carries the local dashboard token. The independent read-only ORBIT view
is outside /api/ and checks its own scoped grant.
It is never a cookie: browsers send those to every port of a machine, so an application written by
an agent would receive it as soon as the user opens that application on localhost.

A web page the user happens to visit can reach localhost too, so three more things are checked: the
Host header (against DNS rebinding), the Origin of every change, and that changes come as JSON.
"""

from __future__ import annotations

import hmac
from urllib.parse import urlsplit

from starlette.requests import HTTPConnection

SAFE_METHODS = ("GET", "HEAD", "OPTIONS")


class Gate:
    def __init__(self, token: str, hosts: set[str]) -> None:
        self.token = token
        self.hosts = {"localhost", "127.0.0.1", "[::1]", *hosts}

    def refusal(self, request: HTTPConnection) -> tuple[int, str] | None:
        """Status and reason if the request has to be refused, whoever sent it."""
        if _hostname(request.headers.get("host", "")) not in self.hosts:
            return 421, "unknown host"
        if request.scope["method"] in SAFE_METHODS:
            return None
        origin = request.headers.get("origin")
        if origin and urlsplit(origin).netloc != request.headers.get("host"):
            return 403, "foreign origin"
        # A confirmation without overrides has no representation to label as JSON.
        if (
            request.scope["method"] == "POST"
            and request.scope["path"].startswith("/api/proposals/")
            and request.headers.getlist("content-length") == ["0"]
            and "transfer-encoding" not in request.headers
            and "content-type" not in request.headers
        ):
            return None
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            return 415, "changes have to be sent as application/json"
        return None

    def knows(self, request: HTTPConnection) -> bool:
        return hmac.compare_digest(given_token(request).encode(), self.token.encode())


def given_token(request: HTTPConnection) -> str:
    scheme, _, given = request.headers.get("authorization", "").partition(" ")
    return given.strip() if scheme.lower() == "bearer" else ""


def _hostname(host: str) -> str:
    return host.rsplit(":", 1)[0].lower() if not host.endswith("]") else host.lower()
