"""An agent from a script, in place of the real adapters (`--fake`). It spends nothing and changes no file.

It behaves as the contract asks of a host: a message is written down before it counts, the same `message_id` is taken
once, and every event has its `n` in `run_dir/fake.jsonl` before anybody sees it. It lives inside the service, so after
a crash `reattach` reads the file and goes on with the script from there.

Words in square brackets in the first message of a turn change the script: `[steps=5] [delay=0.05] [hang] [fail]
[limit] [ask] [die]`. How it takes a message in the middle of a turn is `steer`, per agent.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from .types import AdapterEvent, CannotSteer, How, Mode, Probe, Session, SessionGone, Steer, Window
from .util import new_id, now

FILE = "fake.jsonl"


def read_log(run_dir: Path) -> list[dict[str, Any]]:
    """A torn last line comes from a crash in the middle of a write: it never counted."""
    content = (run_dir / FILE).read_bytes()
    return [json.loads(line) for line in content[: content.rfind(b"\n") + 1].splitlines()]


class FakeSession:
    def __init__(self, run_dir: Path, steer: Steer, records: list[dict[str, Any]]) -> None:
        self.path = run_dir / FILE
        self.steer = steer
        self.native_id: str | None = None
        self.log: list[AdapterEvent] = []
        self.taken: dict[str, dict[str, Any]] = {}
        self.answers: dict[str, dict[str, Any]] = {}
        self.stopped: set[str] = set()
        self.finished: set[str | None] = set()
        self.noticed: set[str] = set()
        self.played: dict[str | None, int] = {}
        self.gone = False
        self.changed = asyncio.Event()
        self.player: asyncio.Task[None] | None = None
        for record in records:
            self._apply(record)

    # -- the contract ------------------------------------------------------------------------

    async def send(self, text: str, mode: Mode, *, message_id: str, turn_id: str) -> How:
        await asyncio.sleep(0)
        if message_id in self.taken:
            how: How = self.taken[message_id]["how"]
            return how
        if self.gone:
            raise SessionGone
        how = "next_turn"
        if self._unfinished():
            if mode == "now" and self.steer == "native":
                how = "steered"
            elif mode == "now" or self.steer == "none":
                raise CannotSteer
        self._record({"kind": "message", "message_id": message_id, "turn_id": turn_id, "text": text, "how": how})
        self.play()
        return how

    async def stop(self) -> None:
        if turns := [turn["turn_id"] for turn in self._unfinished()]:
            self._record({"kind": "stop", "turns": turns})
            while self._unfinished() and not self.gone:
                await self._wait(None)

    async def answer(self, permission_id: str, allow: bool, note: str = "") -> None:
        if permission_id not in self.answers:
            self._record({"kind": "answer", "permission_id": permission_id, "allow": allow, "note": note})

    async def events(self, after: int = 0) -> AsyncIterator[AdapterEvent]:
        while True:
            while after < len(self.log):
                after += 1
                yield self.log[after - 1]
            if self.gone:
                return
            await self._wait(None)

    async def close(self) -> None:
        self.gone = True
        if self.player:
            self.player.cancel()
        self._wake()

    # -- the file ----------------------------------------------------------------------------

    def _record(self, record: dict[str, Any]) -> None:
        with self.path.open("ab") as file:
            file.write(json.dumps(record, ensure_ascii=False).encode() + b"\n")
        self._apply(record)

    def _apply(self, record: dict[str, Any]) -> None:
        match record["kind"]:
            case "open":
                self.native_id = record["native_id"]
            case "message":
                self.taken[record["message_id"]] = record
            case "answer":
                self.answers[record["permission_id"]] = record
            case "stop":
                self.stopped |= set(record["turns"])
            case "die":
                self.gone = True
            case "event":
                event = AdapterEvent(record["n"], record["at"], record["type"], record["data"], record["turn_id"])
                self.log.append(event)
                if event.type == "turn.finished":
                    self.finished.add(event.turn_id)
                if aside := event.data.get("aside"):
                    self.noticed.add(aside)
                else:
                    self.played[event.turn_id] = self.played.get(event.turn_id, 0) + 1
        self._wake()

    def _wake(self) -> None:
        self.changed.set()
        self.changed = asyncio.Event()

    async def _wait(self, seconds: float | None) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.changed.wait(), seconds)

    # -- the script --------------------------------------------------------------------------

    def _unfinished(self) -> list[dict[str, Any]]:
        return [m for m in self.taken.values() if m["how"] != "steered" and m["turn_id"] not in self.finished]

    def play(self) -> None:
        if not self.gone and (self.player is None or self.player.done()):
            self.player = asyncio.create_task(self._play())

    async def _play(self) -> None:
        while turns := self._unfinished():
            await self._turn(turns[0])
            if self.gone:
                return

    async def _turn(self, message: dict[str, Any]) -> None:
        turn_id, text = message["turn_id"], message["text"]
        words = dict(re.findall(r"\[(\w+)(?:=([\d.]+))?\]", text))
        delay = float(words.get("delay") or 0.005)
        played = self.played.get(turn_id, 0)  # before a crash
        for type, data in self._script(message, words):
            if type == "wait.forever":
                while turn_id not in self.stopped:
                    self._notice_steered(turn_id)
                    await self._wait(None)
            elif type == "wait.answer":
                while turn_id not in self.stopped and data["permission_id"] not in self.answers:
                    await self._wait(None)
                continue
            elif type == "die":
                self._record({"kind": "die"})
                return
            elif played:
                played -= 1
                continue
            else:
                self._notice_steered(turn_id)
            if turn_id in self.stopped:
                self._event(turn_id, "turn.finished", {"outcome": "stopped", "summary": ""})
                return
            self._event(turn_id, type, data)
            if type != "turn.finished":
                await asyncio.sleep(delay)

    def _script(self, message: dict[str, Any], words: dict[str, str]) -> list[tuple[str, dict[str, Any]]]:
        key = message["message_id"]
        script: list[tuple[str, dict[str, Any]]] = [
            ("turn.started", {"agent": "fake", "model": "script"}),
            ("turn.status", {"status": "thinking", "text": "Думает"}),
        ]
        for step in range(int(words.get("steps") or 1)):
            block, parts = f"{key}-{step}", ["Понял: ", message["text"][:200], " 👍 готово."]
            script += [("text.delta", {"block_id": block, "text": part}) for part in parts]
            script += [
                ("text.done", {"block_id": block, "text": "".join(parts)}),
                ("tool.started", {"tool_id": f"{block}-t", "kind": "read", "title": "Читает README.md"}),
                ("tool.finished", {"tool_id": f"{block}-t", "ok": True}),
            ]
        if "ask" in words:
            facts = {"action": "command", "command": "rmdir /s /q build", "cwd": ".", "paths": ["build"]}
            script += [
                ("permission.asked", {"permission_id": f"{key}-p", "agent": "fake", "reason": "", **facts}),
                ("wait.answer", {"permission_id": f"{key}-p"}),
            ]
        if "hang" in words:
            script.append(("wait.forever", {}))
        if "die" in words:
            script.append(("die", {}))
        outcome = "limit" if "limit" in words else "failed" if "fail" in words else "completed"
        if outcome == "limit":
            script.append(("limit.reached", {"agent": "fake", "resets_at": None}))
        script.append(("turn.finished", {"outcome": outcome, "summary": "Сценарий закончен"}))
        return script

    def _notice_steered(self, turn_id: str) -> None:
        """Show that a message from the middle of the work has arrived."""
        for message in list(self.taken.values()):
            if message["how"] == "steered" and message["message_id"] not in self.noticed:
                key = message["message_id"]
                data = {"block_id": f"{key}-s", "text": f"Учту: {message['text'][:200]}", "aside": key}
                self._event(turn_id, "text.done", data)

    def _event(self, turn_id: str, type: str, data: dict[str, Any]) -> None:
        self._record(
            {"kind": "event", "n": len(self.log) + 1, "turn_id": turn_id, "at": now(), "type": type, "data": data}
        )


class FakeAdapters:
    def __init__(self, steer: dict[str, Steer] | None = None) -> None:
        self.steer: dict[str, Steer] = {"claude": "after_turn", "codex": "native", **(steer or {})}

    async def open(
        self, agent: str, cwd: Path, run_dir: Path, *, resume: str | None = None, model: str | None = None
    ) -> Session:
        run_dir.mkdir(parents=True, exist_ok=True)
        session = FakeSession(run_dir, self.steer[agent], [])
        session._record(
            {"kind": "open", "agent": agent, "native_id": resume or new_id("fake"), "resumed": bool(resume)}
        )
        return session

    async def reattach(self, run_dir: Path) -> Session | None:
        if not (run_dir / FILE).exists() or not (records := read_log(run_dir)):
            return None
        torn = (run_dir / FILE).read_bytes()
        (run_dir / FILE).write_bytes(torn[: torn.rfind(b"\n") + 1])
        session = FakeSession(run_dir, self.steer[records[0]["agent"]], records)
        if session.gone:
            for message in session._unfinished():
                session._event(message["turn_id"], "turn.finished", {"outcome": "interrupted", "summary": ""})
        session.play()
        return session

    async def probe(self, agent: str) -> Probe:
        return Probe(installed=True, version="сценарий", signed_in=True, steer=self.steer[agent])

    async def limits(self, agent: str) -> list[Window] | None:
        return None
