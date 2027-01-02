"""What the user can do with projects, chats and messages, and what the window reads.

Every command is one transaction. Whatever follows from it (starting an agent) is the job of the engine.
"""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import paths
from .faults import fault
from .rules import ONLY_ONCE, grant_key
from .store import Event, Row, Store, Tx
from .types import AGENTS
from .util import AppError, new_id, now, stamp

BIN_DAYS = 30
TEXT_LIMIT = 200_000
SETTINGS: dict[str, Any] = {"check_updates": True, "theme": "system"}


# -- objects as the window sees them ---------------------------------------------------------------


def project_object(row: Row) -> Row:
    return {"id": row["id"], "name": row["name"], "path": row["path"], "trusted": bool(row["trusted"])}


def chat_object(row: Row) -> Row:
    return {
        **{k: row[k] for k in ("id", "project_id", "title", "agent", "state", "waits_for", "deleted_at", "purge_at")},
        "archived": bool(row["archived"]),
        "updated_at": row["updated_at"],
        "auto_continue": {"on": bool(row["auto_on"]), "share": row["auto_share"]},
    }


def get_chat(tx: Tx, chat_id: str, *, in_bin: bool = False) -> Row:
    row = tx.one("SELECT * FROM chats WHERE id = ? AND purging = 0", chat_id)
    if not row:
        raise AppError(404, "chat_not_found", "Такого чата нет.")
    if row["deleted_at"] and not in_bin:
        raise AppError(409, "chat_deleted", "Чат в корзине. Сначала восстановите его.")
    return row


def chat_changed(tx: Tx, chat_id: str, **values: Any) -> Row:
    """Change a chat and tell the window. Nothing is written if nothing is different."""
    before = tx.one("SELECT * FROM chats WHERE id = ?", chat_id)
    assert before
    if changed := {k: v for k, v in values.items() if before[k] != v}:
        changed["updated_at"] = now()
        names = ", ".join(f"{name} = ?" for name in changed)  # column names of ours, never input
        tx.run(f"UPDATE chats SET {names} WHERE id = ?", *changed.values(), chat_id)
        before |= changed
        tx.event("chat.changed", chat_object(before), chat_id=chat_id)
    return before


def open_turn(tx: Tx, chat_id: str) -> Row | None:
    return tx.one("SELECT * FROM turns WHERE chat_id = ? AND state != 'finished' ORDER BY rowid LIMIT 1", chat_id)


def open_permissions(tx: Tx, chat_id: str) -> int:
    return int(tx.value("SELECT count(*) FROM permissions WHERE chat_id = ? AND state = 'open'", chat_id))


def close_permission(tx: Tx, row: Row, answer: str, by: str, note: str = "") -> None:
    """The one place where an open request gets its end, in the table and in the journal."""
    state = "closed" if by == "rule" else "answered"
    tx.run("UPDATE permissions SET state = ?, allow = ?, note = ?, by = ? WHERE id = ?",
           state, int(answer != "no"), note, by, row["id"])  # fmt: skip
    tx.event("permission.answered", {"permission_id": row["id"], "answer": answer, "by": by},
             chat_id=row["chat_id"], turn_id=row["turn_id"])  # fmt: skip


def add_message(tx: Tx, chat_id: str, client_id: str, text: str, mode: str, prefix: str | None = None) -> str:
    message_id = new_id("msg")
    tx.run("INSERT INTO messages (id, chat_id, client_id, text, mode, state, prefix, created_at) "
           "VALUES (?, ?, ?, ?, ?, 'queued', ?, ?)", message_id, chat_id, client_id, text, mode, prefix, now())  # fmt: skip
    tx.event(
        "message.added", {"message_id": message_id, "client_id": client_id, "text": text, "mode": mode}, chat_id=chat_id
    )
    tx.event("message.state", {"message_id": message_id, "state": "queued"}, chat_id=chat_id)
    return message_id


def message_state(tx: Tx, message: Row, state: str, **extra: Any) -> None:
    tx.run("UPDATE messages SET state = ?, sending = 0 WHERE id = ?", state, message["id"])
    tx.event("message.state", {"message_id": message["id"], "state": state, **extra},
             chat_id=message["chat_id"], turn_id=message["turn_id"])  # fmt: skip


# -- commands ----------------------------------------------------------------------------------------


class Commands:
    def __init__(self, store: Store, data: Path) -> None:
        self.store = store
        self.data = data

    def open_project(self, path: str) -> Row:
        folder = paths.final(path)
        paths.refuse_too_wide(folder, self.data)
        with self.store.write() as tx:
            if known := tx.one("SELECT * FROM projects WHERE path_key = ?", paths.key(folder)):
                return project_object(known)
            project = {"id": new_id("prj"), "name": folder.name, "path": str(folder), "trusted": False}
            tx.run("INSERT INTO projects (id, name, path, path_key, created_at) VALUES (?, ?, ?, ?, ?)",
                   project["id"], project["name"], project["path"], paths.key(folder), now())  # fmt: skip
            tx.event("project.changed", project)
            return project

    def trust(self, project_id: str) -> Row:
        with self.store.write() as tx:
            project = tx.one("SELECT * FROM projects WHERE id = ?", project_id)
            if not project:
                raise AppError(404, "project_not_found", "Такого проекта нет.")
            if not project["trusted"]:
                tx.run("UPDATE projects SET trusted = 1 WHERE id = ?", project_id)
                project["trusted"] = 1
                tx.event("project.changed", project_object(project))
            return project_object(project)

    def alive_snapshots(self, days: int) -> dict[str, set[str]]:
        """Names of the snapshots that can still be needed, per project."""
        alive: dict[str, set[str]] = {row["id"]: set() for row in self.store.read.all("SELECT id FROM projects")}
        since = stamp(datetime.now(UTC) - timedelta(days=days))
        turns = "SELECT t.id, c.project_id FROM turns t JOIN chats c ON c.id = t.chat_id WHERE t.created_at > ?"
        for row in self.store.read.all(turns, since):
            alive[row["project_id"]] |= {f"{row['id']}/before", f"{row['id']}/after"}
        return alive

    def new_chat(self, project_id: str, agent: str) -> Row:
        known_agent(agent)
        with self.store.write() as tx:
            if not tx.one("SELECT id FROM projects WHERE id = ?", project_id):
                raise AppError(404, "project_not_found", "Такого проекта нет.")
            chat_id, at = new_id("cht"), now()
            tx.run("INSERT INTO chats (id, project_id, agent, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                   chat_id, project_id, agent, at, at)  # fmt: skip
            chat = chat_object(get_chat(tx, chat_id))
            tx.event("chat.changed", chat, chat_id=chat_id)
            return chat

    def change_chat(
        self, chat_id: str, title: str | None = None, archived: bool | None = None, agent: str | None = None
    ) -> Row:
        values: dict[str, Any] = {}
        with self.store.write() as tx:
            chat = get_chat(tx, chat_id)
            if title is not None:
                if not (title := " ".join(title.split())[:200]):
                    raise AppError(422, "title_empty", "Название не может быть пустым.")
                values["title"] = title
            if archived is not None:
                values["archived"] = int(archived)
            if agent is not None and agent != chat["agent"]:
                known_agent(agent)
                if tx.value("SELECT count(*) FROM messages WHERE chat_id = ?", chat_id):
                    raise AppError(409, "use_switch", "В чате уже есть сообщения. Смените агента с карточкой передачи.")
                values["agent"] = agent
            return chat_object(chat_changed(tx, chat_id, **values))

    def auto_continue(self, chat_id: str, on: bool, share: float) -> Row:
        with self.store.write() as tx:
            get_chat(tx, chat_id)
            if not on:
                tx.run("UPDATE chats SET auto_base = NULL WHERE id = ?", chat_id)
            return chat_object(chat_changed(tx, chat_id, auto_on=int(on), auto_share=share))

    def delete_chat(self, chat_id: str) -> Row:
        with self.store.write() as tx:
            chat = get_chat(tx, chat_id, in_bin=True)
            if chat["deleted_at"]:
                return chat_object(chat)
            on_its_way = "SELECT id FROM messages WHERE chat_id = ? AND state = 'queued' AND turn_id IS NOT NULL"
            if open_turn(tx, chat_id) or tx.one(on_its_way, chat_id):
                raise AppError(409, "chat_busy", "Агент ещё работает. Сначала остановите его.")
            tx.run("UPDATE messages SET held = 1 WHERE chat_id = ? AND state = 'queued'", chat_id)
            at = datetime.now(UTC)
            return chat_object(
                chat_changed(tx, chat_id, deleted_at=stamp(at), purge_at=stamp(at + timedelta(days=BIN_DAYS)),
                             state="idle", waits_for=None)
            )  # fmt: skip

    def restore_chat(self, chat_id: str) -> Row:
        with self.store.write() as tx:
            get_chat(tx, chat_id, in_bin=True)
            return chat_object(chat_changed(tx, chat_id, deleted_at=None, purge_at=None))

    def say(self, chat_id: str, client_id: str, text: str, mode: str, can_steer: bool) -> Row:
        """Save a message. What is answered here is on the disk."""
        with self.store.write() as tx:
            chat = get_chat(tx, chat_id)
            known = tx.one("SELECT * FROM messages WHERE chat_id = ? AND client_id = ?", chat_id, client_id)
            if known:
                return {"message_id": known["id"], "state": known["state"]}
            if not text.strip():
                raise AppError(422, "text_empty", "Пустое сообщение отправить нельзя.")
            if len(text) > TEXT_LIMIT:
                raise AppError(413, "text_too_long", f"Сообщение длиннее {TEXT_LIMIT} знаков.")
            if not tx.value("SELECT trusted FROM projects WHERE id = ?", chat["project_id"]):
                raise AppError(409, "project_untrusted", "Сначала подтвердите, что доверяете этой папке.")
            first = "SELECT id FROM messages WHERE chat_id = ? AND state = 'queued' AND mode = 'now' AND held = 0"
            if mode == "now" and not can_steer and (open_turn(tx, chat_id) or tx.one(first, chat_id)):
                raise cannot_steer()
            message_id = add_message(tx, chat_id, client_id, text, mode)
            if mode == "queue" and chat["state"] == "limit":  # it waits for the reset like the others
                tx.run("UPDATE messages SET held = 1 WHERE id = ?", message_id)
            if not chat["title"]:
                chat_changed(tx, chat_id, title=" ".join(text.split())[:80])
        fault("message.recorded")
        return {"message_id": message_id, "state": "queued"}

    def answer(self, permission_id: str, answer: str, note: str) -> str:
        """What the user says to a request. Returns the chat. The engine passes the answer on."""
        with self.store.write() as tx:
            row = tx.one("SELECT * FROM permissions WHERE id = ?", permission_id)
            if not row or (row["by"] == "rule" and row["state"] == "answered"):
                raise AppError(404, "permission_not_found", "Такого запроса нет.")
            if row["state"] != "open":
                raise AppError(409, "permission_closed", "На этот запрос уже есть ответ, или агент закончил.")
            chat = get_chat(tx, row["chat_id"])
            facts = json.loads(row["facts"])
            if answer == "project":
                if row["risk"] in ONLY_ONCE:
                    raise AppError(409, "only_once", "Такое действие разрешается только один раз.")
                tx.run("INSERT OR IGNORE INTO grants (project_id, key, created_at) VALUES (?, ?, ?)",
                       chat["project_id"], grant_key(facts), now())  # fmt: skip
            if answer != "no":  # the user has seen the command: what it does now is agreed
                tx.run("DELETE FROM redefined WHERE chat_id = ?", chat["id"])
            close_permission(tx, row, answer, "user", note)
            if open_turn(tx, chat["id"]) and not open_permissions(tx, chat["id"]):
                chat_changed(tx, chat["id"], state="working")
            return str(chat["id"])

    def unqueue(self, chat_id: str, message_id: str) -> Row:
        with self.store.write() as tx:
            get_chat(tx, chat_id)
            message = tx.one("SELECT * FROM messages WHERE chat_id = ? AND id = ?", chat_id, message_id)
            if not message:
                raise AppError(404, "message_not_found", "Такого сообщения нет.")
            if message["state"] != "removed":
                if message["state"] != "queued" or message["turn_id"]:
                    raise AppError(409, "message_sent", "Сообщение уже ушло агенту.")
                message_state(tx, message, "removed")
            return {"message_id": message_id, "state": "removed"}

    def purge(self, runs: Path) -> None:
        """Empty the bin after 30 days, and remove what runs without a chat have left."""
        with self.store.write() as tx:
            for chat in tx.all("SELECT id FROM chats WHERE purge_at <= ?", now()):
                tx.run("UPDATE chats SET purging = 1 WHERE id = ?", chat["id"])
                for table in ("events", "messages", "turns", "runs", "permissions", "redefined"):
                    tx.run(f"DELETE FROM {table} WHERE chat_id = ?", chat["id"])
                tx.run("DELETE FROM chats WHERE id = ?", chat["id"])
        known = {row["id"] for row in self.store.read.all("SELECT id FROM runs")}
        for folder in runs.glob("run_*"):
            if folder.name not in known:
                shutil.rmtree(folder, ignore_errors=True)

    def keep_limits(self, agent: str, windows: list[Row]) -> None:
        with self.store.write() as tx:
            keep_limits(tx, agent, {"windows": windows})

    def warn_about_keys(self, names: list[str]) -> None:
        """Л2: a key in the environment of the user does not reach the agents. Said once for the same keys."""
        with self.store.write() as tx:
            said = tx.value("SELECT value FROM settings WHERE key = '_keys_said'")
            if json.dumps(names) == (said or "[]"):
                return
            tx.run("INSERT INTO settings (key, value) VALUES ('_keys_said', ?) "
                   "ON CONFLICT (key) DO UPDATE SET value = excluded.value", json.dumps(names))  # fmt: skip
            if names:
                text = f"В системе задано: {', '.join(names)}. С этим агенты работали бы за деньги. NEXUS им это не передаёт."
                tx.event("notice", {"level": "warning", "code": "api_key", "text": text})

    def change_settings(self, values: dict[str, Any]) -> Row:
        with self.store.write() as tx:
            for name, value in values.items():
                tx.run("INSERT INTO settings (key, value) VALUES (?, ?) "
                       "ON CONFLICT (key) DO UPDATE SET value = excluded.value", name, json.dumps(value))  # fmt: skip
        return self.settings()

    # -- reading -----------------------------------------------------------------------------

    def settings(self) -> Row:
        rows = self.store.read.all("SELECT key, value FROM settings")
        return {**SETTINGS, **{row["key"]: json.loads(row["value"]) for row in rows if row["key"] in SETTINGS}}

    def overview(self) -> Row:
        tx = self.store.read
        return {
            "projects": [project_object(row) for row in tx.all("SELECT * FROM projects ORDER BY created_at, id")],
            "chats": [
                chat_object(r) for r in tx.all("SELECT * FROM chats WHERE purging = 0 ORDER BY updated_at DESC, id")
            ],
            "settings": self.settings(),
        }

    def events(self, chat_id: str, before: int | None, limit: int) -> tuple[list[Event], bool]:
        get_chat(self.store.read, chat_id, in_bin=True)
        return self.store.events_before(chat_id, before, limit)

    def chat(self, chat_id: str) -> Row:
        return chat_object(get_chat(self.store.read, chat_id, in_bin=True))

    def agent_of(self, chat_id: str) -> str:
        return str(get_chat(self.store.read, chat_id, in_bin=True)["agent"])

    def limits(self, agent: str) -> Any:
        found = self.store.read.value("SELECT windows FROM limits WHERE agent = ?", agent)
        return json.loads(found) if found else None


def keep_limits(tx: Tx, agent: str, data: Row, at: str | None = None) -> None:
    """Windows that are not mentioned keep what was known: a program may tell about one of them only."""
    before = json.loads(tx.value("SELECT windows FROM limits WHERE agent = ?", agent) or "[]")
    merged = {(w["group_id"], w["window"]): w for w in [*before, *(data.get("windows") or [])]}
    windows = list(merged.values())
    if windows == before:
        return
    tx.run("INSERT INTO limits (agent, windows) VALUES (?, ?) "
           "ON CONFLICT (agent) DO UPDATE SET windows = excluded.windows", agent, json.dumps(windows))  # fmt: skip
    tx.event("limits.changed", {"agent": agent, "windows": windows}, at=at)


def known_agent(agent: str) -> None:
    if agent not in AGENTS:
        raise AppError(422, "unknown_agent", "Такого агента нет.")


def cannot_steer() -> AppError:
    return AppError(
        409, "cannot_steer", "Этот агент не принимает сообщения посреди работы. "
        "Поставьте сообщение в очередь или остановите агента.",
    )  # fmt: skip
