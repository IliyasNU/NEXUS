"""What the host asks of the part that speaks the language of one program (adapters/claude.py, adapters/codex.py)."""

from __future__ import annotations

from typing import Any, Literal, Protocol

Data = dict[str, Any]
Outcome = Literal["completed", "stopped", "failed", "limit", "interrupted"]


class NotTaken(Exception):
    """The program has refused a message. It can be sent again."""


class Host(Protocol):
    """What a driver may use."""

    stopping: bool
    """The user has pressed stop: an end that looks like an error is none."""

    def emit(self, type: str, data: Data) -> None: ...
    def status(self, status: str, text: str) -> None: ...
    def write(self, message: Data) -> None: ...
    def named(self, native_id: str) -> None: ...
    def ready(self) -> None: ...
    def seen(self, message_id: str) -> None: ...
    def finish(self, outcome: Outcome, summary: str = "", tokens: int | None = None) -> None: ...
    def give_up(self, text: str, code: str = "agent_failed") -> None: ...


class Driver(Protocol):
    def start(self) -> None:
        """The program runs. Introduce yourself, and call `host.ready()` when it can take a message."""

    def on(self, message: Data) -> None:
        """One line of its output."""

    async def begin(self, message_id: str, text: str) -> None:
        """Start a turn."""

    async def steer(self, message_id: str, text: str) -> None:
        """Say something in the middle of a turn. Raises NotTaken if the program has certainly not taken it."""

    async def interrupt(self) -> None:
        """Ask for the end of the turn. The end itself is reported with `host.finish`."""

    def left_over(self, message_ids: list[str]) -> None:
        """A turn has ended without these messages and the host has begun the next one for them."""

    def answer(self, permission_id: str, allow: bool, note: str) -> None: ...
