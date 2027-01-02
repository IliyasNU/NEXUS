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
from collections.abc import Coroutine
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..host.paths import final, inside
from . import paths
from .commands import (
    chat_changed,
    close_permission,
    get_chat,
    keep_limits,
    message_state,
    open_permissions,
    open_turn,
)
from .faults import fault
from .rules import Look, defines_commands, risk_of
from .store import Row, Store, Tx
from .stream import Hub
from .types import AdapterEvent, Adapters, CannotSteer, Session, SessionGone
from .util import new_id, now

log = logging.getLogger("nexus2")
OUTPUT_LIMIT = 200_000
LOST = "Связь с агентом пропала в момент отправки. Неизвестно, дошло ли сообщение, поэтому само оно не повторяется."
OUTCOMES = ("completed", "stopped", "failed", "limit", "interrupted")


@dataclass
class Live:
    run: Row
    session: Session
    reader: asyncio.Task[None]


class Engine:
    def __init__(self, store: Store, hub: Hub, adapters: Adapters, runs: Path) -> None:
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
                self._interrupted(chat_id)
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
        tx.run("UPDATE messages SET turn_id = ?, into_turn = ? WHERE id = ?", turn_id, into, message["id"])
        return {**message, "turn_id": turn_id, "into_turn": into}

    def _taken_by(self, tx: Tx, chat: Row) -> str | None:
        """Another chat that works in this folder, in one above it or below it."""
        mine = tx.value("SELECT path_key FROM projects WHERE id = ?", chat["project_id"])
        busy = tx.all(
            "SELECT c.id, p.path_key FROM chats c JOIN projects p ON p.id = c.project_id WHERE c.id != ? AND ("
            "c.id IN (SELECT chat_id FROM turns WHERE state != 'finished') OR "
            "c.id IN (SELECT chat_id FROM messages WHERE state = 'queued' AND turn_id IS NOT NULL))",
            chat["id"],
        )
        return next((row["id"] for row in busy if paths.overlap(mine, row["path_key"])), None)

    def _new_turn(self, tx: Tx, chat: Row, turn_id: str | None = None, state: str = "starting") -> str:
        turn_id = turn_id or new_id("trn")
        tx.run("INSERT OR IGNORE INTO turns (id, chat_id, agent, state, created_at) VALUES (?, ?, ?, ?, ?)",
               turn_id, chat["id"], chat["agent"], state, now())  # fmt: skip
        return turn_id

    async def _deliver(self, message: Row) -> None:
        chat_id = message["chat_id"]
        for _ in range(2):
            try:
                live = await self._connect(chat_id, start=not message["sending"])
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
                how = await live.session.send(
                    message["text"], message["mode"], message_id=message["id"], turn_id=message["turn_id"]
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
                continue
            except Exception:
                log.exception("a message could not be passed on")
                self._failed(message, LOST)
                return
            fault("send.returned")
            self._delivered(message, how)
            fault("send.recorded")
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
        return self._attach(run, session)

    def _attach(self, run: Row, session: Session) -> Live:
        live = Live(run, session, asyncio.create_task(self._read(run, session)))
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
                self._ingest(run, session, event)
        except Exception:
            log.exception("reading the events of an agent failed")
        with contextlib.suppress(Exception):
            await session.close()
        # The process is over. What it had begun will not be finished by anybody.
        with self.store.write() as tx:
            tx.run("UPDATE runs SET closed = 1 WHERE id = ?", run["id"])
        self._interrupted(chat_id)

    def _interrupted(self, chat_id: str) -> None:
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
            return False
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
        data = {"summary": "", "files": files, "checks": [], "unverified": [], **data, "outcome": outcome}
        tx.event("turn.finished", data, chat_id=chat_id, turn_id=turn["id"], at=at)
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
            self.kick(chat_id)
            self._kick_waiting()

    def _kick_waiting(self) -> None:
        """A folder may have become free."""
        for chat in self.store.read.all("SELECT id FROM chats WHERE state = 'waiting' ORDER BY updated_at"):
            self.kick(chat["id"])


def _hold(tx: Tx, chat_id: str) -> None:
    """Nothing of what waits goes out before the user says so. What is on its way is not touched."""
    tx.run("UPDATE messages SET held = 1 WHERE chat_id = ? AND state = 'queued' AND turn_id IS NULL", chat_id)
