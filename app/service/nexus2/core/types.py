"""What the core and the adapters say to each other (docs/nexus-2/contract.md, "Adapters")."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

Mode = Literal["now", "queue"]
How = Literal["steered", "next_turn", "after_stop"]
Steer = Literal["native", "after_turn", "none"]

AGENTS = {"claude": "Claude Code", "codex": "Codex"}


class CannotSteer(Exception):
    """The program takes no message in the middle of a turn. The message was not passed on."""


class SessionGone(Exception):
    """The program behind this session has ended. The message was certainly not passed on."""


@dataclass(frozen=True)
class AdapterEvent:
    n: int
    at: str
    type: str
    data: dict[str, Any]
    turn_id: str | None = None
    """Optional. Without it the core works out the turn from the order of the events."""


@dataclass(frozen=True)
class Window:
    window: str
    used: float | None
    resets_at: str | None = None
    group_id: str = "default"
    group: str | None = None


@dataclass(frozen=True)
class Probe:
    installed: bool
    version: str | None = None
    signed_in: bool | None = None
    missing: list[str] = field(default_factory=list)
    steer: Steer = "none"


class Session(Protocol):
    native_id: str | None

    async def send(self, text: str, mode: Mode, *, message_id: str, turn_id: str) -> How: ...
    async def stop(self) -> None: ...
    async def answer(self, permission_id: str, allow: bool, note: str = "") -> None: ...
    def events(self, after: int = 0) -> AsyncIterator[AdapterEvent]: ...
    async def close(self) -> None: ...


class Adapters(Protocol):
    """The module `nexus2.adapters`, or `fake.FakeAdapters` in its place."""

    async def open(
        self, agent: str, cwd: Path, run_dir: Path, *, resume: str | None = None, model: str | None = None
    ) -> Session: ...
    async def reattach(self, run_dir: Path) -> Session | None: ...
    async def probe(self, agent: str) -> Probe: ...
    async def limits(self, agent: str) -> list[Window] | None: ...
