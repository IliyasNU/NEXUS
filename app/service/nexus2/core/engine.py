"""Gets messages to the agents and what they say into the journal.

The service can die between any two lines. So every step is written down before it is taken, and can be taken again:

1. `_claim`: a message gets its turn. From here the folder is taken.
2. `_connect`: the process of the chat is found again or started.
3. `sending = 1`, then `send`. After a crash the same `message_id` is sent again, and the host takes it only once.
4. `_ingest`: an event and its number `n` are stored together, so none is stored twice.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import subprocess
from collections.abc import Callable, Coroutine
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Any

from ..host.paths import final, inside
from . import paths
from .commands import (
    Commands,
    add_message,
    chat_changed,
    close_permission,
    get_chat,
    keep_limits,
    message_state,
    open_permissions,
    open_turn,
)
from .evidence import GO_ON, card, clean, proof, text_of, tokens
from .faults import fault
from .rules import Look, defines_commands, risk_of
from .snapshots import DAYS, NoSnapshot, Snapshots
from .store import Row, Store, Tx
from .stream import Hub
from .types import AGENTS, AdapterEvent, Adapters, CannotSteer, Session, SessionGone
from .util import AppError, new_id, now

log = logging.getLogger("nexus2")
OUTPUT_LIMIT = 200_000
LOST = "Связь с агентом пропала в момент отправки. Неизвестно, дошло ли сообщение, поэтому само оно не повторяется."
OUTCOMES = ("completed", "stopped", "failed", "limit", "interrupted")


@dataclass
class Live:
    run: Row
    session: Session
    reader: asyncio.Task[None]
    resumed: bool = False
    """Started just now with the session of an earlier process, which the program may not know any more."""


class Engine:
    def __init__(
        self, store: Store, hub: Hub, adapters: Adapters, runs: Path, ready: Callable[[str], bool] = lambda _: True
    ) -> None:
        self.snapshots = Snapshots(runs.parent / "undo")
        self.ready = ready
        """Whether an agent is installed and signed in."""
        self.changed: dict[str, list[str]] = {}
        """Files a turn has changed, between its last snapshot and its entry in the journal."""
        self.undoing: dict[str, str] = {}
        self.store = store
        self.hub = hub
        self.adapters = adapters
        self.runs = runs
        self.live: dict[str, Live] = {}
        self.locks: dict[str, asyncio.Lock] = {}
        self.tasks: set[asyncio.Task[Any]] = set()
        self.closing = False

    # -- life of the service -----------------------------------------------------------------

    def start(self) -> None:
        """Find the agents that worked on while the service was away, and go on with what was left undone."""
        unfinished = self.store.read.all(
            "SELECT id FROM chats WHERE id IN (SELECT chat_id FROM turns WHERE state != 'finished') "
            "OR id IN (SELECT chat_id FROM messages WHERE state = 'queued')"
        )
        for chat in unfinished:
            self._spawn(self._recover(chat["id"]))

    async def close(self) -> None:
        """The service ends, the agents do not."""
        self.closing = True
        tasks = [*self.tasks, *(live.reader for live in self.live.values())]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def busy(self) -> bool:
        """Work that goes on, or a message on its way."""
        turns, messages = "turns WHERE state != 'finished'", "messages WHERE state = 'queued' AND held = 0"
        left = self.store.read.value(f"SELECT 1 FROM {turns} UNION ALL SELECT 1 FROM {messages}")
        return bool(self.tasks) or left is not None

    def _spawn(self, work: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(work)
        self.tasks.add(task)
        task.add_done_callback(self._ended)

    def _ended(self, task: asyncio.Task[Any]) -> None:
        self.tasks.discard(task)
        if not task.cancelled() and (error := task.exception()):
            log.error("a step of the engine failed", exc_info=error)

    def _lock(self, chat_id: str) -> asyncio.Lock:
        return self.locks.setdefault(chat_id, asyncio.Lock())

    async def _recover(self, chat_id: str) -> None:
        async with self._lock(chat_id):
            if open_turn(self.store.read, chat_id) and not await self._connect(chat_id, start=False):
                await self._interrupted(chat_id)
        if (turn := open_turn(self.store.read, chat_id)) and turn["stop"]:
            await self._stop_session(chat_id)
        await self._pump(chat_id)

    # -- what the user asks for --------------------------------------------------------------

    def kick(self, chat_id: str) -> None:
        self._spawn(self._pump(chat_id))

    async def stop(self, chat_id: str) -> None:
        with self.store.write() as tx:
            get_chat(tx, chat_id)
            tx.run("UPDATE turns SET stop = 1 WHERE chat_id = ? AND state != 'finished'", chat_id)
            tx.run(
                "UPDATE messages SET stop = 1 WHERE chat_id = ? AND state = 'queued' AND turn_id IS NOT NULL", chat_id
            )
            _hold(tx, chat_id)
            if not open_turn(tx, chat_id):
                chat_changed(tx, chat_id, state="idle", waits_for=None)
        fault("stop.recorded")
        await self._stop_session(chat_id)
        # The turn ends in the journal only after the last snapshot. Whoever gets an answer may begin the next one.
        end = asyncio.get_running_loop().time() + 30
        while open_turn(self.store.read, chat_id) and chat_id in self.live and asyncio.get_running_loop().time() < end:
            await asyncio.sleep(0.02)

    async def _stop_session(self, chat_id: str) -> None:
        if live := self.live.get(chat_id):
            await live.session.stop()

    def go_on(self, chat_id: str) -> None:
        with self.store.write() as tx:
            get_chat(tx, chat_id)
            tx.run("UPDATE messages SET held = 0 WHERE chat_id = ? AND state = 'queued'", chat_id)
            if not open_turn(tx, chat_id):
                chat_changed(tx, chat_id, state="idle")
        self.kick(chat_id)

    def pass_on(self, chat_id: str) -> None:
        """Give the agent the answers it does not have yet."""
        self._spawn(self._pass_on(chat_id))

    async def _pass_on(self, chat_id: str) -> None:
        if not (live := self.live.get(chat_id)):
            return  # when its process is found again, `_attach` comes here once more
        unsent = "SELECT * FROM permissions WHERE run_id = ? AND state = 'answered' AND sent = 0 ORDER BY rowid"
        for row in self.store.read.all(unsent, live.run["id"]):
            try:
                await live.session.answer(row["id"], bool(row["allow"]), row["note"])  # the host takes it only once
            except SessionGone:
                return
            with self.store.write() as tx:
                tx.run("UPDATE permissions SET sent = 1 WHERE id = ?", row["id"])

    def in_background(self, work: Coroutine[Any, Any, None]) -> None:
        self._spawn(work)

    # -- from the queue to the agent ---------------------------------------------------------

    async def _pump(self, chat_id: str) -> None:
        async with self._lock(chat_id):
            while not self.closing:
                with self.store.write() as tx:
                    message = self._claim(tx, chat_id)
                if not message:
                    return
                fault("turn.claimed")
                await self._deliver(message)

    def _claim(self, tx: Tx, chat_id: str) -> Row | None:
        """The message that goes out now, with the turn it belongs to."""
        chat = tx.one("SELECT * FROM chats WHERE id = ?", chat_id)
        if not chat or chat["deleted_at"]:
            return None
        waiting = "SELECT * FROM messages WHERE chat_id = ? AND state = 'queued' "
        if begun := tx.one(waiting + "AND turn_id IS NOT NULL ORDER BY ord LIMIT 1", chat_id):
            return begun
        turn = open_turn(tx, chat_id)
        message = tx.one(waiting + "AND mode = 'now' AND held = 0 ORDER BY ord LIMIT 1", chat_id)
        if not message and not turn:
            first = tx.one(waiting + "AND mode = 'queue' ORDER BY ord LIMIT 1", chat_id)
            message = first if first and not first["held"] else None
        if not message:
            if chat["state"] == "waiting":
                chat_changed(tx, chat_id, state="idle", waits_for=None)
            return None
        if not turn:
            if other := self._taken_by(tx, chat):
                chat_changed(tx, chat_id, state="waiting", waits_for=other)
                return None
            turn_id = self._new_turn(tx, chat)
            chat_changed(tx, chat_id, state="working", waits_for=None)
        else:
            turn_id = new_id("trn")  # used only if the turn ends before the message arrives
        into = turn["id"] if turn else None
        prefix = message["prefix"]
        if not turn and chat["pending"]:
            prefix = f"{prefix}\n\n{chat['pending']}" if prefix else chat["pending"]
            tx.run("UPDATE chats SET pending = NULL WHERE id = ?", chat_id)
        tx.run(
            "UPDATE messages SET turn_id = ?, into_turn = ?, prefix = ? WHERE id = ?",
            turn_id,
            into,
            prefix,
            message["id"],
        )
        return {**message, "turn_id": turn_id, "into_turn": into, "prefix": prefix}

    def _taken_by(self, tx: Tx, chat: Row) -> str | None:
        """Another chat that works in this folder, in one above it or below it."""
        mine = tx.value("SELECT path_key FROM projects WHERE id = ?", chat["project_id"])
        busy = tx.all(
            "SELECT c.id, p.path_key FROM chats c JOIN projects p ON p.id = c.project_id WHERE c.id != ? AND ("
            "c.id IN (SELECT chat_id FROM turns WHERE state != 'finished') OR "
            "c.id IN (SELECT chat_id FROM messages WHERE state = 'queued' AND turn_id IS NOT NULL))",
            chat["id"],
        )
        restoring = ({"id": chat_id, "path_key": key} for chat_id, key in self.undoing.items())
        return next((row["id"] for row in [*busy, *restoring] if paths.overlap(mine, row["path_key"])), None)

    def _new_turn(self, tx: Tx, chat: Row, turn_id: str | None = None, state: str = "starting") -> str:
        turn_id = turn_id or new_id("trn")
        tx.run("INSERT OR IGNORE INTO turns (id, chat_id, agent, state, created_at) VALUES (?, ?, ?, ?, ?)",
               turn_id, chat["id"], chat["agent"], state, now())  # fmt: skip
        return turn_id

    async def _deliver(self, message: Row) -> None:
        chat_id = message["chat_id"]
        snapshot = None
        if not message["into_turn"] and not message["sending"]:
            snapshot = asyncio.create_task(self._before(chat_id, message["turn_id"]))  # the program may start meanwhile
        for _ in range(3):  # the process that was there, its session in a new one, a new session
            try:
                live = await self._connect(chat_id, start=not message["sending"])
                if snapshot:
                    await snapshot
            except Exception as error:
                log.exception("the agent could not be started")
                self._failed(message, f"Агент не запустился: {error}")
                return
            if live is None:  # the process is gone, and with it the answer whether it had got the message
                self._failed(message, LOST)
                return
            if not self._mark_sending(message):
                return
            fault("send.marked")
            try:
                text = f"{message['prefix']}\n\n---\n\n{message['text']}" if message["prefix"] else message["text"]
                how = await live.session.send(
                    text, message["mode"], message_id=message["id"], turn_id=message["turn_id"]
                )
            except CannotSteer:
                if not self._steer_again(message):
                    self._failed(message, "Агент не принимает сообщения посреди работы.", code="cannot_steer")
                return
            except SessionGone:
                with self.store.write() as tx:
                    tx.run("UPDATE messages SET sending = 0 WHERE id = ?", message["id"])
                message = {**message, "sending": 0}
                await self._drop(chat_id, live)
                if live.resumed:
                    message = self._start_anew(message, live)
                continue
            except Exception:
                log.exception("a message could not be passed on")
                self._failed(message, LOST)
                return
            fault("send.returned")
            self._delivered(message, how)
            fault("send.recorded")
            self._spawn(self._remind(chat_id))
            with self.store.write() as tx:
                stop = tx.value("SELECT stop FROM messages WHERE id = ?", message["id"])
                if stop:
                    tx.run("UPDATE turns SET stop = 1 WHERE chat_id = ? AND state != 'finished'", chat_id)
            if stop:
                await live.session.stop()
            return
        self._failed(message, "Агент сразу закрывается.")

    def _mark_sending(self, message: Row) -> bool:
        """False if the user has pressed stop before the agent got anything: then the message waits like the others."""
        with self.store.write() as tx:
            stop = tx.value("SELECT stop FROM messages WHERE id = ?", message["id"])
            if stop and not message["sending"]:
                tx.run("DELETE FROM turns WHERE id = ? AND state = 'starting'", message["turn_id"])
                tx.run("UPDATE messages SET turn_id = NULL, into_turn = NULL, stop = 0, held = 1 WHERE id = ?",
                       message["id"])  # fmt: skip
                self._settle(tx, message["chat_id"])
            else:
                tx.run("UPDATE messages SET sending = 1 WHERE id = ?", message["id"])
                return True
        self._kick_waiting()
        return False

    def _steer_again(self, message: Row) -> bool:
        """The turn that stood in the way has ended meanwhile: the message simply begins the next one."""
        with self.store.write() as tx:
            if open_turn(tx, message["chat_id"]):
                return False
            tx.run("UPDATE messages SET turn_id = NULL, into_turn = NULL, sending = 0 WHERE id = ?", message["id"])
            return True

    def _delivered(self, message: Row, how: str) -> None:
        with self.store.write() as tx:
            chat = tx.one("SELECT * FROM chats WHERE id = ?", message["chat_id"])
            assert chat
            turn_id = message["turn_id"]
            if how == "steered":
                if message["into_turn"]:
                    turn_id = message["into_turn"]
                    tx.run("UPDATE messages SET turn_id = ? WHERE id = ?", turn_id, message["id"])
            else:
                self._new_turn(tx, chat, turn_id)
            message_state(tx, {**message, "turn_id": turn_id}, "delivered", how=how)
            self._settle(tx, chat["id"])

    def _failed(self, message: Row, reason: str, **extra: Any) -> None:
        with self.store.write() as tx:
            # A turn that never began leaves no trace, but the folder is free again.
            tx.run("DELETE FROM turns WHERE id = ? AND state = 'starting'", message["turn_id"])
            message_state(tx, message, "failed", reason=reason, **extra)
            if not open_turn(tx, message["chat_id"]):
                _hold(tx, message["chat_id"])
            self._settle(tx, message["chat_id"])
        self._kick_waiting()

    # -- the process of a chat ---------------------------------------------------------------

    async def _connect(self, chat_id: str, start: bool = True) -> Live | None:
        """The session of a chat. With `start=False` only the one that was there, or None if it is lost."""
        if live := self.live.get(chat_id):
            if not live.reader.done():
                return live
            await self._drop(chat_id, live)
        tx = self.store.read
        chat = tx.one("SELECT c.*, p.path FROM chats c JOIN projects p ON p.id = c.project_id WHERE c.id = ?", chat_id)
        assert chat
        runs = "SELECT * FROM runs WHERE chat_id = ? AND agent = ? ORDER BY rowid DESC LIMIT 1"
        run = tx.one(runs, chat_id, chat["agent"])
        resume = run["native_id"] if run else None
        if run and not run["closed"]:
            try:
                session = await self.adapters.reattach(self.runs / run["id"])
            except Exception:
                log.exception("the process of a chat could not be found again")
                session = None
            if session:
                return self._attach(run, session)
            with self.store.write() as writing:
                writing.run("UPDATE runs SET closed = 1 WHERE id = ?", run["id"])
        if not start:
            return None
        run = {"id": new_id("run"), "chat_id": chat_id, "agent": chat["agent"], "n": 0, "reread": 0}
        with self.store.write() as writing:
            writing.run("INSERT INTO runs (id, chat_id, agent, native_id, created_at) VALUES (?, ?, ?, ?, ?)",
                        run["id"], chat_id, chat["agent"], resume, now())  # fmt: skip
        fault("run.recorded")
        session = await self.adapters.open(chat["agent"], Path(chat["path"]), self.runs / run["id"], resume=resume)
        fault("run.opened")
        return self._attach(run, session, bool(resume))

    def _attach(self, run: Row, session: Session, resumed: bool = False) -> Live:
        live = Live(run, session, asyncio.create_task(self._read(run, session)), resumed)
        self.live[run["chat_id"]] = live
        self.pass_on(run["chat_id"])
        return live

    async def _drop(self, chat_id: str, live: Live) -> None:
        await asyncio.wait([live.reader], timeout=5)  # what the program said last still counts
        live.reader.cancel()
        await asyncio.gather(live.reader, return_exceptions=True)
        if self.live.get(chat_id) is live:
            del self.live[chat_id]
        with self.store.write() as tx:
            tx.run("UPDATE runs SET closed = 1 WHERE id = ?", live.run["id"])

    async def _read(self, run: Row, session: Session) -> None:
        chat_id = run["chat_id"]
        try:
            async for event in session.events(after=run["reread"]):
                if event.type == "turn.finished" and event.n > run["n"]:
                    await self._after(chat_id)  # before anybody else may work in this folder
                self._ingest(run, session, event)
        except Exception:
            log.exception("reading the events of an agent failed")
        with contextlib.suppress(Exception):
            await session.close()
        # The process is over. What it had begun will not be finished by anybody.
        with self.store.write() as tx:
            tx.run("UPDATE runs SET closed = 1 WHERE id = ?", run["id"])
        await self._interrupted(chat_id)

    async def _interrupted(self, chat_id: str) -> None:
        await self._after(chat_id)
        with self.store.write() as tx:
            turn = open_turn(tx, chat_id)
            not_sent = "SELECT id FROM messages WHERE chat_id = ? AND state = 'queued' AND turn_id = ?"
            if turn and not tx.one(not_sent, chat_id, turn["id"]):
                self._finish(tx, chat_id, turn, {"outcome": "interrupted", "summary": ""}, None)
        self._after_turn(chat_id)

    # -- from the agent to the journal -------------------------------------------------------

    def _ingest(self, run: Row, session: Session, event: AdapterEvent) -> None:
        chat_id, data = run["chat_id"], event.data
        if event.type == "text.delta":
            turn = open_turn(self.store.read, chat_id)
            turn_id = event.turn_id or (turn["id"] if turn else None)
            again = event.n <= run["n"]
            self.hub.delta(chat_id, turn_id, str(data.get("block_id")), str(data.get("text", "")), event.n, quiet=again)
            if event.n == run["n"]:
                self.hub.snapshot(chat_id)
            return
        if event.type == "text.done":
            self.hub.end_block(chat_id, str(data.get("block_id")))
        if event.n <= run["n"]:  # read again only for the text that was being written
            if event.n == run["n"]:
                self.hub.snapshot(chat_id)
            return
        fault("ingest.before")
        with self.store.write() as tx:
            finished = self._record(tx, run, event)
            open_blocks = self.hub.blocks.get(chat_id, {}).values()
            reread = min([event.n, *(block.first_n - 1 for block in open_blocks)])
            tx.run("UPDATE runs SET n = ?, reread = ?, native_id = coalesce(?, native_id) WHERE id = ?",
                   event.n, reread, session.native_id, run["id"])  # fmt: skip
        run["n"] = event.n
        fault("ingest.recorded")
        if event.type == "permission.asked":
            self.pass_on(chat_id)
        if finished:
            fault("finish.recorded")
            self._after_turn(chat_id)

    def _record(self, tx: Tx, run: Row, event: AdapterEvent) -> bool:
        """One event into the journal. True if it has ended a turn."""
        chat_id, data = run["chat_id"], event.data
        if event.type == "limits.changed":
            keep_limits(tx, run["agent"], data, event.at)
            self._watch_fuse(tx, run)
            return False
        if event.type == "limit.reached":
            tx.run("INSERT INTO limits (agent, windows, blocked) VALUES (?, '[]', ?) "
                   "ON CONFLICT (agent) DO UPDATE SET blocked = excluded.blocked", run["agent"], data.get("resets_at") or "")  # fmt: skip
        live = self.live.get(chat_id)
        if event.type == "notice" and data.get("code") == "agent_failed" and live and live.resumed and run["n"] == 0:
            log.warning("an old session could not be continued: %s", data.get("text"))
            return False  # `_start_anew` tells what comes of it
        if event.type == "message.state":  # the host knows better now what became of a message
            self._corrected(tx, chat_id, data)
            return False
        turn = open_turn(tx, chat_id)
        if event.type == "turn.started":
            turn = self._started(tx, run, event, turn)
            data = {**data, "agent": run["agent"]}
        if event.type == "turn.finished":
            if not turn or (event.turn_id and event.turn_id != turn["id"]):
                return False  # its end is in the journal already
            self._finish(tx, chat_id, turn, data, event.at)
            return True
        if event.type == "permission.asked":
            self._asked(tx, run, data, turn, event.at)
            return False
        if event.type == "permission.gone":
            if row := tx.one("SELECT * FROM permissions WHERE id = ? AND state = 'open'", data["permission_id"]):
                close_permission(tx, row, "no", "rule")
                self._settle(tx, chat_id)
            return False
        if event.type == "file.changed":
            data = {**data, "path": self._in_project(tx, chat_id, str(data.get("path")))}
        if event.type == "file.changed" and defines_commands(str(data.get("path"))):
            tx.run("INSERT OR IGNORE INTO redefined (chat_id, path) VALUES (?, ?)", chat_id, str(data["path"]))
        output = data.get("output")
        if isinstance(output, str) and len(output) > OUTPUT_LIMIT:
            data = {**data, "output": output[:OUTPUT_LIMIT], "cut": True}
        tx.event(event.type, data, chat_id=chat_id, turn_id=turn["id"] if turn else None, at=event.at)
        return False

    def _asked(self, tx: Tx, run: Row, facts: Row, turn: Row | None, at: str) -> None:
        """Harmless: answered here and not worth a line in the chat. Everything else is a question to the user."""
        chat_id, permission_id = run["chat_id"], facts["permission_id"]
        project = tx.one("SELECT p.* FROM projects p JOIN chats c ON c.project_id = p.id WHERE c.id = ?", chat_id)
        assert project
        facts = {**facts, "cwd": facts.get("cwd") or project["path"]}

        def allowed(key: str) -> bool:
            found = tx.value("SELECT 1 FROM grants WHERE project_id = ? AND key = ?", project["id"], key)
            return bool(found)

        changed = {row["path"] for row in tx.all("SELECT path FROM redefined WHERE chat_id = ?", chat_id)}
        risk = risk_of(facts, Look(project["path"], allowed, changed))
        turn_id = turn["id"] if turn else None
        state, by = ("open", None) if risk else ("answered", "rule")
        tx.run("INSERT OR IGNORE INTO permissions (id, chat_id, turn_id, run_id, facts, risk, state, allow, by) "
               "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", permission_id, chat_id, turn_id, run["id"],
               json.dumps(facts, ensure_ascii=False), risk, state, int(not risk), by)  # fmt: skip
        if risk:
            tx.event("permission.asked", {**facts, "risk": risk}, chat_id=chat_id, turn_id=turn_id, at=at)
            tx.event(
                "turn.status", {"status": "permission", "text": "Ждёт вашего ответа"}, chat_id=chat_id, turn_id=turn_id
            )
            chat_changed(tx, chat_id, state="asking")

    def _in_project(self, tx: Tx, chat_id: str, path: str) -> str:
        """As the user knows it: from the folder of the project."""
        root = tx.value("SELECT p.path FROM projects p JOIN chats c ON c.project_id = p.id WHERE c.id = ?", chat_id)
        real = final(path, root)
        return str(Path(real).relative_to(root)).replace("\\", "/") if real and inside(real, root) else path

    def _corrected(self, tx: Tx, chat_id: str, data: Row) -> None:
        if message := tx.one("SELECT * FROM messages WHERE chat_id = ? AND id = ?", chat_id, data["message_id"]):
            turn = open_turn(tx, chat_id)
            if data["state"] == "delivered" and turn:
                message["turn_id"] = turn["id"]
                tx.run("UPDATE messages SET turn_id = ? WHERE id = ?", turn["id"], message["id"])
            more = {name: value for name, value in data.items() if name not in ("message_id", "state")}
            message_state(tx, message, data["state"], **more)

    def _started(self, tx: Tx, run: Row, event: AdapterEvent, turn: Row | None) -> Row:
        if not turn or turn["state"] == "running":
            # A message for the turn that has just ended began a new one before `send` returned.
            on_its_way = tx.value(
                "SELECT turn_id FROM messages WHERE chat_id = ? AND state = 'queued' AND sending = 1", run["chat_id"]
            )
            turn_id = event.turn_id or on_its_way or new_id("trn")
            self._new_turn(tx, {"id": run["chat_id"], "agent": run["agent"]}, turn_id)
            turn = {"id": turn_id}
            last = tx.value(
                "SELECT after FROM turns WHERE chat_id = ? AND id != ? ORDER BY rowid DESC LIMIT 1",
                run["chat_id"],
                turn_id,
            )
            tx.run("UPDATE turns SET before = coalesce(before, ?) WHERE id = ?", last, turn_id)
            chat_changed(tx, run["chat_id"], state="working", waits_for=None)
        tx.run("UPDATE turns SET state = 'running' WHERE id = ?", turn["id"])
        return turn

    def _finish(self, tx: Tx, chat_id: str, turn: Row, data: Row, at: str | None) -> None:
        for block_id, block in self.hub.take_blocks(chat_id).items():  # cut off in the middle: keep what there is
            tx.event("text.done", {"block_id": block_id, "text": block.text}, chat_id=chat_id, turn_id=turn["id"])
        for row in tx.all("SELECT * FROM permissions WHERE chat_id = ? AND state = 'open'", chat_id):
            close_permission(tx, row, "no", "rule")  # nobody waits for the answer any more
        outcome = data.get("outcome") if data.get("outcome") in OUTCOMES else "failed"
        tx.run("UPDATE turns SET state = 'finished', outcome = ? WHERE id = ?", outcome, turn["id"])
        changes = "events WHERE chat_id = ? AND turn_id = ? AND type = 'file.changed'"
        files = [
            r["path"] for r in tx.all(f"SELECT DISTINCT data ->> 'path' AS path FROM {changes}", chat_id, turn["id"])
        ]
        files = self.changed.pop(turn["id"], files)  # also what commands have changed, and not what was changed back
        for path in filter(defines_commands, files):
            tx.run("INSERT OR IGNORE INTO redefined (chat_id, path) VALUES (?, ?)", chat_id, path)
        data = {"summary": "", "files": files, **proof(tx, chat_id, turn["id"], files), **data, "outcome": outcome}
        if data.get("tokens"):
            own = sum(
                tokens(r["prefix"] or "") for r in tx.all("SELECT prefix FROM messages WHERE turn_id = ?", turn["id"])
            )
            data["tokens"] = {"agent": max(0, data["tokens"].get("agent", 0) - own), "nexus": own}
        tx.event("turn.finished", data, chat_id=chat_id, turn_id=turn["id"], at=at)
        if outcome == "completed":
            tx.run("UPDATE limits SET blocked = NULL WHERE agent = ?", turn["agent"])
        if outcome in ("failed", "limit", "interrupted") or (outcome == "stopped" and turn["stop"]):
            _hold(tx, chat_id)  # the user decides whether the rest still makes sense
        self._settle(tx, chat_id)

    def _settle(self, tx: Tx, chat_id: str) -> None:
        """The state of a chat after a turn has ended or a message has gone."""
        if open_turn(tx, chat_id):
            chat_changed(tx, chat_id, state="asking" if open_permissions(tx, chat_id) else "working", waits_for=None)
            return
        last = tx.value("SELECT outcome FROM turns WHERE chat_id = ? ORDER BY rowid DESC LIMIT 1", chat_id)
        chat_changed(tx, chat_id, state="limit" if last == "limit" else "idle", waits_for=None)

    def _after_turn(self, chat_id: str) -> None:
        if not self.closing:
            chat = self.store.read.one("SELECT state, auto_on FROM chats WHERE id = ?", chat_id)
            if chat and chat["state"] == "limit" and chat["auto_on"]:
                self._spawn(self._go_on_by_itself(chat_id))
            self.kick(chat_id)
            self._kick_waiting()

    def _kick_waiting(self) -> None:
        """A folder may have become free."""
        for chat in self.store.read.all("SELECT id FROM chats WHERE state = 'waiting' ORDER BY updated_at"):
            self.kick(chat["id"])

    # -- files before and after --------------------------------------------------------------

    def _project(self, chat_id: str) -> Row:
        found = self.store.read.one(
            "SELECT p.* FROM projects p JOIN chats c ON c.project_id = p.id WHERE c.id = ?", chat_id
        )
        assert found
        return found

    async def _before(self, chat_id: str, turn_id: str) -> None:
        """Nothing is sent before this is done: otherwise the first change could not be taken back."""
        project = self._project(chat_id)
        if self.store.read.value("SELECT before FROM turns WHERE id = ?", turn_id):
            return
        work = asyncio.create_task(
            asyncio.to_thread(self.snapshots.take, project["id"], Path(project["path"]), f"{turn_id}/before")
        )
        try:
            done, _ = await asyncio.wait({work}, timeout=1.5)
            if not done:
                with self.store.write() as tx:
                    text = "Запоминает файлы, чтобы изменения можно было отменить"
                    tx.event("turn.status", {"status": "thinking", "text": text}, chat_id=chat_id, turn_id=turn_id)
            tree = await work
        except NoSnapshot as reason:
            self._cannot_undo(chat_id, str(reason))
        except Exception:
            log.exception("no snapshot before a turn")
            self._cannot_undo(chat_id, "Не удалось запомнить файлы. Отменить изменения этого хода будет нельзя.")
        else:
            with self.store.write() as tx:
                tx.run("UPDATE turns SET before = ? WHERE id = ?", tree, turn_id)

    def _cannot_undo(self, chat_id: str, text: str) -> None:
        with self.store.write() as tx:
            said = "SELECT 1 FROM events WHERE chat_id = ? AND type = 'notice' AND data ->> 'text' = ?"
            if not tx.value(said, chat_id, text):
                tx.event("notice", {"level": "warning", "code": "no_undo", "text": text}, chat_id=chat_id)

    async def _after(self, chat_id: str) -> None:
        turn = open_turn(self.store.read, chat_id)
        if not turn or not turn["before"]:
            return
        project = self._project(chat_id)
        root = Path(project["path"])
        try:
            tree = await asyncio.to_thread(self.snapshots.take, project["id"], root, f"{turn['id']}/after")
            entries = await asyncio.to_thread(self.snapshots.entries, project["id"], root, turn["before"], tree)
        except Exception:
            log.exception("no snapshot after a turn")
            return
        self.changed[turn["id"]] = [entry.path for entry in entries]
        with self.store.write() as tx:
            tx.run("UPDATE turns SET after = ? WHERE id = ?", tree, turn["id"])

    async def warm(self, project_id: str) -> None:
        """The first snapshot of a big project takes a while. So it is made while the user writes."""
        path = self.store.read.value("SELECT path FROM projects WHERE id = ?", project_id)
        with contextlib.suppress(NoSnapshot, OSError, subprocess.CalledProcessError):
            await asyncio.to_thread(self.snapshots.take, project_id, Path(path), "warm")

    async def forget_snapshots(self, commands: Commands) -> None:
        await asyncio.to_thread(self.snapshots.forget, commands.alive_snapshots(DAYS))

    def _turn(self, chat_id: str, turn_id: str | None) -> Row | None:
        tx = self.store.read
        if turn_id:
            return tx.one("SELECT * FROM turns WHERE chat_id = ? AND id = ?", chat_id, turn_id)
        # The last one that has changed something, or the one that runs.
        return tx.one("SELECT * FROM turns WHERE chat_id = ? AND before IS NOT NULL AND (after IS NULL OR after != before) "
                      "ORDER BY rowid DESC LIMIT 1", chat_id)  # fmt: skip

    async def changes(self, chat_id: str, turn_id: str | None) -> Row:
        get_chat(self.store.read, chat_id, in_bin=True)
        turn = self._turn(chat_id, turn_id)
        if not turn or not turn["before"]:
            return {"turn_id": turn_id, "files": [], "undo": "none"}
        project = self._project(chat_id)
        root = Path(project["path"])
        try:
            after = turn["after"] or await asyncio.to_thread(self.snapshots.take, project["id"], root, "now")
            files = await asyncio.to_thread(self.snapshots.changes, project["id"], root, turn["before"], after)
        except NoSnapshot as reason:
            raise AppError(409, "no_undo", str(reason)) from reason
        except subprocess.CalledProcessError as error:
            raise AppError(410, "snapshot_gone", f"Снимок этого хода уже удалён: он хранится {DAYS} дней.") from error
        state = "done" if turn["undone"] else "possible" if turn["after"] and files else "none"
        return {"turn_id": turn["id"], "files": files, "undo": state}

    async def undo(self, chat_id: str, turn_id: str, skip_conflicts: bool) -> Row:
        get_chat(self.store.read, chat_id)
        turn = self._turn(chat_id, turn_id)
        if not turn or not turn["before"] or not turn["after"]:
            raise AppError(409, "no_undo", "У этого хода нет снимка, отменить его нельзя.")
        project = self._project(chat_id)
        root = Path(project["path"])
        async with self._lock(chat_id):
            if self.store.read.value("SELECT undone FROM turns WHERE id = ?", turn_id):
                raise AppError(409, "undone", "Этот ход уже отменён.")
            busy = open_turn(self.store.read, chat_id)
            if busy or self._taken_by(self.store.read, get_chat(self.store.read, chat_id)):
                raise AppError(409, "chat_busy", "В этой папке работает агент. Сначала остановите его.")
            self.undoing[chat_id] = project["path_key"]
            try:
                entries = await asyncio.to_thread(
                    self.snapshots.entries, project["id"], root, turn["before"], turn["after"]
                )
                conflicts = await asyncio.to_thread(self.snapshots.conflicts, root, entries)
                if conflicts and not skip_conflicts:
                    raise AppError(409, "edited_since", "Эти файлы менялись после агента.", files=conflicts)
                files, skipped = await asyncio.to_thread(
                    self.snapshots.restore, project["id"], root, entries, set(conflicts)
                )
            except subprocess.CalledProcessError as error:
                raise AppError(
                    410, "snapshot_gone", f"Снимок этого хода уже удалён: он хранится {DAYS} дней."
                ) from error
            finally:
                del self.undoing[chat_id]
            with self.store.write() as tx:
                tx.run("UPDATE turns SET undone = 1 WHERE id = ?", turn_id)
                tx.event("undo.done", {"turn_id": turn_id, "files": files, "skipped": skipped}, chat_id=chat_id)
                known = tx.value("SELECT pending FROM chats WHERE id = ?", chat_id)
                text = "Пользователь отменил изменения одного из прошлых ходов. Снова как раньше: " + ", ".join(
                    files[:50]
                )
                tx.run("UPDATE chats SET pending = ? WHERE id = ?", f"{known}\n\n{text}" if known else text, chat_id)
        self.kick(chat_id)
        self._kick_waiting()
        return {"turn_id": turn_id, "files": files, "skipped": skipped}

    # -- another agent -----------------------------------------------------------------------

    def handoff(self, chat_id: str, to: str) -> Row:
        chat = get_chat(self.store.read, chat_id)
        self._can_go_to(chat, to)
        return card(self.store.read, chat_id)

    def _can_go_to(self, chat: Row, to: str) -> None:
        if to == chat["agent"]:
            raise AppError(409, "same_agent", "В этом чате уже работает этот агент.")
        if not self.ready(to):
            raise AppError(409, "agent_not_ready", "Этот агент не установлен, или в нём не выполнен вход.")

    async def switch(self, chat_id: str, to: str, given: Row, by: str = "user") -> None:
        """The next agent begins at once, with the card in front of its first message."""
        found = clean(given)
        with self.store.write() as tx:
            chat = get_chat(tx, chat_id)
            self._can_go_to(chat, to)
            if open_turn(tx, chat_id) or tx.one(
                "SELECT id FROM messages WHERE chat_id = ? AND state = 'queued' AND turn_id IS NOT NULL", chat_id
            ):
                raise AppError(409, "chat_busy", "Агент ещё работает. Сначала остановите его.")
            tx.event("agent.switched", {"from": chat["agent"], "to": to, "card": found,
                                        "not_transferred": found["not_transferred"], "by": by}, chat_id=chat_id)  # fmt: skip
            base = tx.value("SELECT windows FROM limits WHERE agent = ?", to) if by == "auto" else None
            tx.run("UPDATE chats SET auto_base = ?, pending = NULL WHERE id = ?", base, chat_id)
            tx.run("UPDATE messages SET held = 0 WHERE chat_id = ? AND state = 'queued'", chat_id)
            chat_changed(tx, chat_id, agent=to, state="idle")
            step = f": {found['next_step']}" if found["next_step"] else "."
            add_message(tx, chat_id, new_id("sw"), GO_ON + step, "now", text_of(found, chat["agent"]))
        if live := self.live.get(chat_id):
            with contextlib.suppress(Exception):
                await live.session.close()
            await self._drop(chat_id, live)
        self.kick(chat_id)

    async def _go_on_by_itself(self, chat_id: str) -> None:
        """А6. Only as long as it is known what this costs."""
        chat = self.store.read.one("SELECT * FROM chats WHERE id = ?", chat_id)
        to = next((agent for agent in AGENTS if chat and agent != chat["agent"]), None)
        if not chat or not to:
            return
        reason = ""
        if not self.ready(to):
            reason = f"{AGENTS[to]} не установлен, или в нём не выполнен вход"
        elif self._blocked(to):
            reason = f"у {AGENTS[to]} лимит тоже закончился"
        else:
            with contextlib.suppress(Exception):
                if (fresh := await self.adapters.limits(to)) is not None:
                    with self.store.write() as tx:
                        keep_limits(tx, to, {"windows": [asdict(window) for window in fresh]})
            windows = json.loads(self.store.read.value("SELECT windows FROM limits WHERE agent = ?", to) or "[]")
            if not any(window["used"] is not None for window in windows):
                reason = f"{AGENTS[to]} не сообщает свой лимит"
        try:
            if not reason:
                await self.switch(chat_id, to, card(self.store.read, chat_id), "auto")
                return
        except AppError as error:
            reason = error.message
        with self.store.write() as tx:
            text = f"Само дальше не пошло: {reason}. Решите, как продолжить."
            tx.event("notice", {"level": "warning", "code": "auto_stopped", "text": text}, chat_id=chat_id)

    def _blocked(self, agent: str) -> bool:
        until = self.store.read.value("SELECT blocked FROM limits WHERE agent = ?", agent)
        return until is not None and (until == "" or until > now())

    def _watch_fuse(self, tx: Tx, run: Row) -> None:
        """The other subscription may be used up to `share` more than it was when NEXUS has switched to it by itself."""
        chat = tx.one("SELECT * FROM chats WHERE id = ?", run["chat_id"])
        if not chat or chat["auto_base"] is None or chat["agent"] != run["agent"]:
            return
        windows = json.loads(tx.value("SELECT windows FROM limits WHERE agent = ?", run["agent"]) or "[]")
        base = {(w["group_id"], w["window"]): w for w in json.loads(chat["auto_base"])}
        tripped = False
        for window in windows:
            key = (window["group_id"], window["window"])
            begin = base.setdefault(key, window)
            if window["used"] is None:
                continue
            if begin["used"] is None or window["used"] < begin["used"]:  # known only now, or the window has begun anew
                base[key] = {**window, "used": 0.0 if begin["used"] is not None else window["used"]}
            tripped = tripped or window["used"] - base[key]["used"] >= chat["auto_share"] - 1e-9
        tx.run(
            "UPDATE chats SET auto_base = ? WHERE id = ?",
            None if tripped else json.dumps(list(base.values())),
            chat["id"],
        )
        if tripped:
            share = round(chat["auto_share"] * 100)
            text = f"Предохранитель: {AGENTS[run['agent']]} потратил {share} % лимита с момента переключения. Дальше решаете вы."
            tx.event("notice", {"level": "warning", "code": "fuse", "text": text}, chat_id=chat["id"])
            _hold(tx, chat["id"])
            self._spawn(self.stop(chat["id"]))

    def _start_anew(self, message: Row, live: Live) -> Row:
        """The program does not know its session any more. Our journal does: the chat goes on with the card."""
        with self.store.write() as tx:
            tx.run(
                "UPDATE runs SET native_id = NULL WHERE chat_id = ? AND agent = ?",
                message["chat_id"],
                live.run["agent"],
            )
            found = card(tx, message["chat_id"])
            found["instructions"] = [text for text in found["instructions"] if text != message["text"]]
            prefix = text_of(found, live.run["agent"])
            tx.run("UPDATE messages SET prefix = ? WHERE id = ?", prefix, message["id"])
            text = "Агент не нашёл свой прежний разговор. NEXUS передал ему краткую карточку работы."
            tx.event("notice", {"level": "warning", "code": "anew", "text": text}, chat_id=message["chat_id"])
        return {**message, "prefix": prefix}

    # -- reminder ----------------------------------------------------------------------------

    async def _remind(self, chat_id: str) -> None:
        """W6: once per chat, with its first message, and once a day per project. Only local facts, nothing is sent."""
        if self.store.read.value("SELECT count(*) FROM messages WHERE chat_id = ?", chat_id) != 1:
            return
        project, today = self._project(chat_id), date.today().isoformat()
        if project["reminded_on"] == today:
            return
        if not (count := await asyncio.to_thread(unpushed, Path(project["path"]))):
            return
        with self.store.write() as tx:
            tx.run("UPDATE projects SET reminded_on = ? WHERE id = ?", today, project["id"])
            text = f"Не отправлено на GitHub: {count} {plural(count, 'коммит', 'коммита', 'коммитов')}. Если диск сломается, их не вернуть."
            tx.event("notice", {"level": "info", "code": "unpushed", "text": text}, chat_id=chat_id)


def unpushed(root: Path) -> int:
    """Commits that no remote has, as far as this computer knows. 0 without a repository or without a remote."""

    def git(*arguments: str) -> str:
        done = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "-C", str(root), *arguments], capture_output=True, check=False, timeout=20,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )  # fmt: skip
        return done.stdout.decode("utf-8", "replace").strip() if done.returncode == 0 else ""

    try:
        if not git("remote"):
            return 0
        return int(git("rev-list", "--count", "HEAD", "--not", "--remotes") or 0)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 0


def plural(count: int, one: str, few: str, many: str) -> str:
    if count % 100 in range(11, 15) or count % 10 not in range(1, 5):
        return many
    return one if count % 10 == 1 else few


def _hold(tx: Tx, chat_id: str) -> None:
    """Nothing of what waits goes out before the user says so. What is on its way is not touched."""
    tx.run("UPDATE messages SET held = 1 WHERE chat_id = ? AND state = 'queued' AND turn_id IS NULL", chat_id)
