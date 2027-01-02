from __future__ import annotations

import secrets
from datetime import UTC, datetime
from typing import Any


class AppError(Exception):
    """Something the user can understand. `message` is Russian, `code` is for the window."""

    def __init__(self, status: int, code: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.status, self.code, self.message, self.details = status, code, message, details

    def body(self) -> dict[str, Any]:
        error: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details:
            error["details"] = self.details
        return {"error": error}


def stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def now() -> str:
    return stamp(datetime.now(UTC))


def new_id(kind: str) -> str:
    return f"{kind}_{secrets.token_hex(10)}"
