"""`Session` of the contract: the end of the pipe that the service holds. All state is with the host."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import os
import secrets
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from ..core.types import AdapterEvent, CannotSteer, How, Mode, SessionGone
from ..host.log import Reader, Record
from ..host.pipe import Line, connect

START = 20.0


class HostSession:
    def __init__(self, run_dir: Path, native_id: str | None) -> None:
        self.run_dir = run_dir
        self.native_id = native_id
        self.line: Line | None = None
        self.waiting: dict[int, asyncio.Future[Record]] = {}
        self.ids = itertools.count(1)
        self.changed = asyncio.Event()
        self.listener: asyncio.Task[None] | None = None
        self.taken: dict[str, How] = {}  # only filled once the host is gone

    def attach(self, line: Line, hello: Record) -> None:
        self.line = line
        self.native_id = hello.get("native_id") or self.native_id
        self.listener = asyncio.create_task(self._listen(line))

    async def _listen(self, line: Line) -> None:
        try:
            while message := await line.read():
                if "native_id" in message:
                    self.native_id = message["native_id"]
                if waiting := self.waiting.pop(message.get("re", 0), None):
                    waiting.set_result(message)
                self.changed.set()
        finally:
            self.line = None
            line.close()
            for waiting in self.waiting.values():
                if not waiting.done():
                    waiting.set_result({"error": "lost"})
            self.waiting.clear()
            self.changed.set()

    async def _ask(self, do: str, **request: Any) -> Record:
        if not self.line:
            return {"error": "lost"}
        number = next(self.ids)
        answer: asyncio.Future[Record] = asyncio.get_running_loop().create_future()
        self.waiting[number] = answer
        self.line.write({"id": number, "do": do, **request})
        return await answer

    # -- the contract ------------------------------------------------------------------------

    async def send(self, text: str, mode: Mode, *, message_id: str, turn_id: str) -> How:
        answer = await self._ask("send", text=text, mode=mode, message_id=message_id, turn_id=turn_id)
        match answer.get("error"):
            case None:
                how: How = answer["how"]
                return how
            case "cannot_steer":
                raise CannotSteer
            case "gone":
                raise SessionGone
            case "lost":  # no host any more: its log knows whether the program could have got the message
                if known := self._taken().get(message_id):
                    return known
                raise SessionGone
        raise RuntimeError(answer.get("text") or "the host does not know whether the message has arrived")

    def _taken(self) -> dict[str, How]:
        reader, taken = Reader(self.run_dir), {}
        while records := reader.read():
            for record in records:
                if "taken" in record:
                    taken[record["taken"]] = record["how"]
                elif "refused" in record:
                    taken.pop(record["refused"], None)
        return taken

    async def stop(self) -> None:
        await self._ask("stop")

    async def answer(self, permission_id: str, allow: bool, note: str = "") -> None:
        answer = await self._ask("answer", permission_id=permission_id, allow=allow, note=note)
        if "error" in answer:
            raise SessionGone

    async def close(self) -> None:
        await self._ask("close")
        if self.listener:
            self.listener.cancel()

    async def events(self, after: int = 0) -> AsyncIterator[AdapterEvent]:
        reader = Reader(self.run_dir)
        while True:
            self.changed.clear()
            alive = self.line is not None  # asked before reading: what came last is not missed
            while records := reader.read():
                for record in records:
                    if "end" in record:
                        return
                    if record.get("native_id"):
                        self.native_id = record["native_id"]
                    if record.get("n", 0) > after:
                        yield AdapterEvent(record["n"], record["at"], record["type"], record["data"], record["turn_id"])
            if not alive:
                return
            await self.changed.wait()


def host_command() -> list[str]:
    if getattr(sys, "frozen", False):
        return [str(Path(sys.executable).with_name("nexus2-host.exe"))]
    return [sys.executable, "-I", "-m", "nexus2.host"]  # isolated: the folder it runs in is never searched for code


async def start(spec: Record, run_dir: Path, env: dict[str, str]) -> HostSession:
    """Start a host that does not belong to this service, and wait until it can be talked to."""
    run_dir.mkdir(parents=True, exist_ok=True)
    spec |= {"run": run_dir.name, "pipe": rf"\\.\pipe\NEXUS2-host-{secrets.token_hex(16)}"}
    (run_dir / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), "utf-8")
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    nothing = subprocess.DEVNULL

    def launch(more: int) -> subprocess.Popen[bytes]:
        return subprocess.Popen(
            [*host_command(), str(run_dir)], cwd=run_dir, env=env, creationflags=flags | more,
            stdin=nothing, stdout=nothing, stderr=nothing,
        )  # fmt: skip

    try:  # if whoever started the service has put it into a job, the host leaves it
        process = launch(subprocess.CREATE_BREAKAWAY_FROM_JOB)
    except PermissionError:
        process = launch(0)
    session = HostSession(run_dir, spec.get("resume"))
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(START):
            while process.poll() is None:
                if await _attach(session, spec["pipe"]):
                    return session
                await asyncio.sleep(0.03)
    if process.poll() is None:
        process.kill()
    raise RuntimeError("часть NEXUS, которая запускает агентов, не отвечает")


async def _attach(session: HostSession, pipe: str) -> bool:
    try:
        line = await connect(pipe)
    except OSError:
        return False
    if not (hello := await line.read()):
        line.close()
        return False
    session.attach(line, hello)
    return True


async def find_again(run_dir: Path) -> HostSession | None:
    """After a restart of the service. The host may have ended meanwhile: its events can be read all the same."""
    try:
        spec = json.loads((run_dir / "spec.json").read_text("utf-8"))
    except (OSError, ValueError):
        return None
    session = HostSession(run_dir, spec.get("resume"))
    for _ in range(5):
        if await _attach(session, spec["pipe"]):
            return session
        if not os.path.exists(run_dir / "log.jsonl"):
            await asyncio.sleep(0.2)  # the service died while the host was starting
    return session if Reader(run_dir).read(1_000_000) else None
