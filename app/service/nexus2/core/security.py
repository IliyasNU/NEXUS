"""Who may talk to the service: the window of this user, with its key.

A web page the user happens to visit can reach 127.0.0.1 too. So besides the key three things are checked: the Host
header (against DNS rebinding), the Origin, and that changes come as JSON, which a foreign page cannot send unasked.
"""

from __future__ import annotations

import hmac
import json

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .util import AppError

CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
}
BODY_LIMIT = 4_000_000


def same(given: str, expected: str) -> bool:
    return hmac.compare_digest(given.encode(), expected.encode())


class Gate:
    def __init__(self, app: ASGIApp, port: int, key: str) -> None:
        self.app = app
        self.host = f"127.0.0.1:{port}"
        self.key = key

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":  # there are no web sockets here
            await send({"type": "websocket.close", "code": 1008})
            return
        if refused := self._refusal(scope["method"], scope["path"], Headers(scope=scope)):
            await _refuse(send, refused)
            return

        async def with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in HEADERS.items():
                    headers[name] = value
                if scope["path"].startswith("/api/"):
                    headers["Cache-Control"] = "no-store"
            await send(message)

        await self.app(scope, receive, with_headers)

    def _refusal(self, method: str, path: str, headers: Headers) -> AppError | None:
        if headers.get("host") != self.host:
            return AppError(421, "foreign_host", "Запрос пришёл не по адресу.")
        if (origin := headers.get("origin")) is not None and origin != f"http://{self.host}":
            return AppError(403, "foreign_origin", "Запрос пришёл с чужой страницы.")
        if not path.startswith("/api/"):
            return None
        scheme, _, key = headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not same(key, self.key):
            return AppError(401, "key_required", "Нет ключа или он неверный.")
        length = headers.get("content-length", "0")
        if "transfer-encoding" in headers or not length.isdigit() or int(length) > BODY_LIMIT:
            return AppError(413, "body_too_long", "Запрос слишком длинный.")
        is_json = headers.get("content-type", "").partition(";")[0].strip().lower() == "application/json"
        if method not in ("GET", "HEAD") and int(length) and not is_json:
            return AppError(415, "json_required", "Запрос должен быть в формате JSON.")
        return None


async def _refuse(send: Send, error: AppError) -> None:
    body = json.dumps(error.body(), ensure_ascii=False).encode()
    headers = {"Content-Type": "application/json", "Content-Length": str(len(body)), **HEADERS}
    await send({"type": "http.response.start", "status": error.status,
                "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()]})  # fmt: skip
    await send({"type": "http.response.body", "body": body})
