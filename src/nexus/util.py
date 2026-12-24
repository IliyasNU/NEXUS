"""Small helpers shared by the whole package."""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any


class NexusError(Exception):
    """An operation was refused. The message is safe to show to the user.

    The template is also the key of its translation (messages.py), so values go in separately.
    """

    def __init__(self, template: str, **values: Any) -> None:
        super().__init__(template.format(**values) if values else template)
        self.template = template
        self.values = values


class NotFound(NexusError):
    pass


class Conflict(NexusError):
    """The object is not in a state that allows the operation."""


def now() -> str:
    """Current UTC time as fixed-width ISO 8601, so string order is time order."""
    return iso(datetime.now(UTC))


def iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def from_epoch(seconds: float | int | None) -> str | None:
    return None if seconds is None else iso(datetime.fromtimestamp(float(seconds), UTC))


def parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def in_seconds(seconds: float) -> str:
    return iso(datetime.now(UTC) + timedelta(seconds=seconds))


def age_seconds(value: str) -> float:
    return (datetime.now(UTC) - parse_iso(value)).total_seconds()


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(5)}"


def write_atomic(path: Path, data: str, mode: int = 0o600) -> None:
    """Write so that readers see either the old file or the complete new one, even after a crash."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def write_json(path: Path, value: Any, mode: int = 0o600) -> None:
    write_atomic(path, json.dumps(value, ensure_ascii=False, indent=1), mode)


def read_json(path: Path) -> Any | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def size_of(folder: Path) -> int:
    """In bytes. Agents may create and delete files meanwhile."""
    total = 0
    for place, _, names in os.walk(folder):
        for name in names:
            with contextlib.suppress(FileNotFoundError):
                total += os.lstat(os.path.join(place, name)).st_size
    return total


def clip(text: str, limit: int, *, tail: bool = False) -> str:
    """Shorten text, saying how much was dropped."""
    if len(text) <= limit:
        return text
    dropped = len(text) - limit
    return (
        f"[... {dropped} chars omitted]\n{text[-limit:]}" if tail else f"{text[:limit]}\n[... {dropped} chars omitted]"
    )
