"""`python -m nexus2.host RUN_DIR`: start the program described in `spec.json` and stay with it until it ends.

The order of things keeps every promise of the contract through a crash of the service at any moment: what comes from
the program is in the log before anybody hears of it, and a `message_id` is in the log before the program gets the message.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import json
import logging
import shutil
import subprocess
import time
from asyncio import windows_utils
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .driver import Data, Driver, NotTaken, Outcome
from .job import CREATE_SUSPENDED, AgentJob, Born
from .log import Reader, Writer
from .pipe import LIMIT, Line, serve

log = logging.getLogger("nexus2.host")
STOP_PATIENCE = 2.5
"""Seconds for the program to end a turn by itself. Then the job is closed (Б5 allows five for everything)."""
START_PATIENCE = 60.0
IDLE = 30 * 60.0
"""A session nobody uses costs memory. It is closed, and the next message opens it again with `resume`."""
RAW_LIMIT = 20_000_000


class Gone(Exception):
    """The program has ended."""


class SessionHost:
    def __init__(self, run_dir: Path, spec: Data) -> None:
        self.run_dir = run_dir
        self.spec = spec
        self.log = Writer(run_dir)
        self.n = 0
        self.native_id: str | None = spec.get("resume")
        self.taken: dict[str, Data] = {}
        self.answers: set[str] = set()
        self.unseen: dict[str, None] = {}  # steered messages the program has not shown to the model yet
        self.turn: str | None = None
        self.stopping = False
        self.ended = False
        self.failure: str | None = None
        self.own: set[Born] | None = None
        self.lines: set[Line] = set()
        self.is_ready = asyncio.Event()
        self.turn_over = asyncio.Event()
        self.over = asyncio.Event()
        self.order = asyncio.Lock()
        self.last_use = time.monotonic()
        self.errors: deque[str] = deque(maxlen=20)
        self.raw = (run_dir / "raw.log").open("ab")
        self.job = AgentJob(spec["run"])
        self.process: Any = None
        self.driver: Driver = _driver(spec["agent"])(self, spec)

    # -- what the driver uses ----------------------------------------------------------------

    def emit(self, type: str, data: Data) -> None:
        self.n += 1
        self.log.write({"n": self.n, "at": _now(), "type": type, "data": data, "turn_id": self.turn})
        for line in self.lines:
            line.write({"n": self.n})

    def status(self, status: str, text: str) -> None:
        if self.turn:
            self.emit("turn.status", {"status": status, "text": text})

    def write(self, message: Data) -> None:
        if self.ended or self.process is None:
            raise Gone
        self.stdin.write(json.dumps(message, ensure_ascii=False).encode() + b"\n")

    def named(self, native_id: str) -> None:
        if native_id != self.native_id:
            self.native_id = native_id
            self.log.write({"native_id": native_id})
            for line in self.lines:
                line.write({"native_id": native_id})

    def ready(self) -> None:
        self.is_ready.set()

    def seen(self, message_id: str) -> None:
        self.unseen.pop(message_id, None)

    def finish(self, outcome: Outcome, summary: str = "", tokens: int | None = None) -> None:
        if not self.turn:
            return
        if self.stopping:
            outcome, summary = "stopped", ""
            self._clean_up()
        data: Data = {"outcome": outcome, "summary": summary}
        if tokens is not None:
            data["tokens"] = {"agent": tokens, "nexus": 0}
        self.emit("turn.finished", data)
        later = list(self.unseen)
        self.unseen.clear()
        self.turn = None
        self.last_use = time.monotonic()
        _stay_awake(False)
        self.turn_over.set()
        if later and self.stopping:
            for message_id in later:
                self.emit("message.state", {
                    "message_id": message_id, "state": "failed",
                    "reason": "Вы остановили работу раньше, чем агент увидел это сообщение.",
                })  # fmt: skip
            self.job.kill_all()  # or the program would begin a turn with them after all
        elif later:  # said in the very last moment: the program begins a turn of its own with it
            message_id = later[-1]
            self._begin_turn(self.taken[message_id]["turn_id"])
            for message_id in later:
                self.emit("message.state", {"message_id": message_id, "state": "delivered", "how": "next_turn"})
            self.driver.left_over(later)

    def give_up(self, text: str, code: str = "agent_failed") -> None:
        """This program must not go on. What it has started ends with it."""
        self.failure = text
        self.emit("notice", {"level": "error", "code": code, "text": text})
        self.job.kill_all()

    # -- what the service asks for -----------------------------------------------------------

    async def send(self, request: Data) -> Data:
        message_id, mode = request["message_id"], request["mode"]
        async with self.order:
            if known := self.taken.get(message_id):
                return {"how": known["how"]}
            await self._until_ready()
            self.last_use = time.monotonic()
            how = "steered" if self.turn else "next_turn"
            if self.turn and mode != "now":
                return {"error": "cannot_steer"}
            record = {"taken": message_id, "how": how, "turn_id": request["turn_id"]}
            self.log.write(record)
            self.taken[message_id] = record
            try:
                if self.turn:
                    self.unseen[message_id] = None
                    await self.driver.steer(message_id, request["text"])
                else:
                    if self.own is None:
                        self.own = self.job.processes()
                    self._begin_turn(request["turn_id"])
                    await self.driver.begin(message_id, request["text"])
            except NotTaken:
                self.unseen.pop(message_id, None)
                del self.taken[message_id]
                self.log.write({"refused": message_id})
                return {"error": "cannot_steer"}
            return {"how": how}

    def _begin_turn(self, turn_id: str) -> None:
        self.turn = turn_id
        self.stopping = False
        self.turn_over = asyncio.Event()
        _stay_awake(True)
        model = {"model": self.spec["model"]} if self.spec.get("model") else {}
        self.emit("turn.started", {"agent": self.spec["agent"], **model})
        self.status("thinking", "Думает")

    async def _until_ready(self) -> None:
        ready, over = asyncio.create_task(self.is_ready.wait()), asyncio.create_task(self.over.wait())
        try:
            await asyncio.wait({ready, over}, timeout=START_PATIENCE, return_when=asyncio.FIRST_COMPLETED)
        finally:
            ready.cancel()
            over.cancel()
        if self.ended:
            raise Gone
        if not self.is_ready.is_set():
            self.give_up("Программа агента запустилась, но не отвечает.")
            raise Gone

    async def stop(self, _: Data) -> Data:
        """Returns when nothing of the turn is left."""
        if self.turn:
            self.stopping = True
            with contextlib.suppress(Gone, TimeoutError):
                async with asyncio.timeout(STOP_PATIENCE):
                    await self.driver.interrupt()
                    await self.turn_over.wait()
            if self.turn:
                self.job.kill_all()
                await self.turn_over.wait()
        self._clean_up()
        return {}

    def _clean_up(self) -> None:
        """End what the agent has started, also in earlier turns. The program itself stays."""
        if self.own is None:
            return
        for _ in range(20):  # a process may start another one while it is being ended
            if not (rest := self.job.processes() - self.own):
                return
            self.job.kill(rest)
            time.sleep(0.02)

    async def answer(self, request: Data) -> Data:
        permission_id = request["permission_id"]
        if permission_id not in self.answers:
            self.log.write({"answer": permission_id, "allow": request["allow"]})
            self.answers.add(permission_id)
            self.driver.answer(permission_id, request["allow"], request.get("note") or "")
        return {}

    async def close(self, _: Data) -> Data:
        self.job.kill_all()
        await self.over.wait()
        return {}

    # -- life of the program -----------------------------------------------------------------

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        server = await serve(self.spec["pipe"], self._talk)
        pipe = subprocess.PIPE
        process = self.process = windows_utils.Popen(  # with pipes that asyncio can wait for
            self.spec["argv"], stdin=pipe, stdout=pipe, stderr=pipe, cwd=self.spec["cwd"],
            creationflags=CREATE_SUSPENDED | subprocess.CREATE_NO_WINDOW,
        )  # fmt: skip
        self.job.adopt(process)
        transport, protocol = await loop.connect_write_pipe(asyncio.streams.FlowControlMixin, process.stdin)
        self.stdin = asyncio.StreamWriter(transport, protocol, None, loop)
        output, errors = await _readable(process.stdout), await _readable(process.stderr)
        with contextlib.suppress(Gone, OSError):
            self.driver.start()
        keeper = asyncio.create_task(self._close_when_idle())
        complaints = asyncio.create_task(self._read_errors(errors))
        await self._read_output(output)
        await asyncio.to_thread(process.wait)
        # Helpers may hold the pipe of the errors open. Whatever is left belongs to nobody now.
        self.job.kill_all()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(complaints, 2)
        keeper.cancel()
        self.ended = True
        if self.turn:
            text = self.failure or f"Программа агента закрылась (код {process.returncode}). {self._last_error()}"
            self.finish("failed", text.strip())
        elif not self.is_ready.is_set() and not self.failure:
            self.emit("notice", {
                "level": "error", "code": "agent_failed",
                "text": f"Агент не запустился (код {process.returncode}). {self._last_error()}".strip(),
            })  # fmt: skip
        self.log.write({"end": process.returncode})
        self.over.set()
        for line in self.lines:
            line.write({"end": True})
        if (temp := Path(self.spec.get("temp", ""))).name == self.run_dir.name:  # ours alone, by its name
            await asyncio.to_thread(shutil.rmtree, temp, True)
        await asyncio.sleep(0.2)  # for the answers that are on their way
        server.close()

    def _last_error(self) -> str:
        return " ".join(self.errors)[-600:]

    async def _read_output(self, output: asyncio.StreamReader) -> None:
        while True:
            try:
                line = await output.readline()
            except ValueError:
                log.error("a line of the program was too long")
                continue
            except OSError:
                return
            if not line:
                return
            self._keep_raw(line)
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if isinstance(message, dict):
                try:
                    self.driver.on(message)
                except Gone:
                    return
                except Exception:  # a message of an unknown shape must not end the conversation
                    log.exception("a message of the program was not understood")

    async def _read_errors(self, errors: asyncio.StreamReader) -> None:
        with contextlib.suppress(OSError, ValueError):
            while line := await errors.readline():
                self._keep_raw(line)
                self.errors.append(line.decode("utf-8", "replace").strip())

    def _keep_raw(self, line: bytes) -> None:
        """What the program really said, for the day when something was not understood. Only on this computer."""
        if self.raw.tell() < RAW_LIMIT:
            self.raw.write(line)
            self.raw.flush()

    async def _close_when_idle(self) -> None:
        while True:
            await asyncio.sleep(60)
            busy = self.turn or (self.own is not None and self.job.processes() - self.own)
            if not busy and time.monotonic() - self.last_use > IDLE:
                self.job.kill_all()
                return

    # -- connections -------------------------------------------------------------------------

    async def _talk(self, line: Line) -> None:
        line.write({"n": self.n, "native_id": self.native_id, "hello": 1})
        self.lines.add(line)
        tasks: set[asyncio.Task[None]] = set()
        try:
            while request := await line.read():
                task = asyncio.create_task(self._serve(line, request))
                tasks.add(task)
                task.add_done_callback(tasks.discard)
        finally:
            self.lines.discard(line)

    async def _serve(self, line: Line, request: Data) -> None:
        handlers = {"send": self.send, "stop": self.stop, "answer": self.answer, "close": self.close}
        try:
            answer = await handlers[request["do"]](request)
        except (Gone, OSError):
            answer = {"error": "gone" if request.get("message_id") not in self.taken else "unknown"}
        except Exception as error:
            log.exception("a request has failed")
            answer = {"error": "failed", "text": str(error)}
        line.write({"re": request["id"], **answer})


async def _readable(pipe: Any) -> asyncio.StreamReader:
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=LIMIT, loop=loop)
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader, loop=loop), pipe)
    return reader


def _driver(agent: str) -> Any:
    if agent == "claude":
        from ..adapters.claude import ClaudeDriver

        return ClaudeDriver
    from ..adapters.codex import CodexDriver

    return CodexDriver


def _stay_awake(on: bool) -> None:
    """The computer does not fall asleep by itself while an agent works. Closing the lid still works."""
    ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | (0x00000001 if on else 0))


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def main(run_dir: Path) -> int:
    logging.basicConfig(
        filename=run_dir / "host.log", encoding="utf-8", level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )  # fmt: skip
    if Reader(run_dir).read():
        log.error("this run was started before")
        return 2
    spec = json.loads((run_dir / "spec.json").read_text("utf-8"))

    async def run() -> None:
        await SessionHost(run_dir, spec).run()

    try:
        asyncio.run(run())
    except Exception:
        log.exception("the host has failed")
        return 1
    return 0
