"""The database: an append-only journal and the tables that are derived from it.

One thread owns the connection, the one of the event loop. Every change of state and its journal entry share one
transaction, so a crash leaves both or none. `synchronous=FULL`: what the user was told is saved survives a power cut.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .util import AppError, now

SCHEMA_VERSION = 3
SCHEMA = """
CREATE TABLE events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT, turn_id TEXT, at TEXT NOT NULL, type TEXT NOT NULL,
  data TEXT NOT NULL
);
CREATE INDEX events_by_chat ON events (chat_id, seq);

CREATE TABLE projects (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, path TEXT NOT NULL, path_key TEXT NOT NULL UNIQUE,
  trusted INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
);
CREATE TABLE chats (
  id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects (id), title TEXT NOT NULL DEFAULT '',
  agent TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'idle', waits_for TEXT, archived INTEGER NOT NULL DEFAULT 0,
  deleted_at TEXT, purge_at TEXT, purging INTEGER NOT NULL DEFAULT 0,
  auto_on INTEGER NOT NULL DEFAULT 0, auto_share REAL NOT NULL DEFAULT 0.5,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE messages (
  ord INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE, chat_id TEXT NOT NULL REFERENCES chats (id),
  client_id TEXT NOT NULL, text TEXT NOT NULL, mode TEXT NOT NULL,
  state TEXT NOT NULL,                     -- queued | delivered | failed | removed
  held INTEGER NOT NULL DEFAULT 0,         -- waits for the user to continue
  turn_id TEXT,                            -- set when it is claimed: the turn it begins or has joined
  into_turn TEXT,                          -- the turn that was running when it was claimed
  sending INTEGER NOT NULL DEFAULT 0,      -- 1: the adapter may or may not have it
  stop INTEGER NOT NULL DEFAULT 0,         -- the user pressed stop while it was on its way
  created_at TEXT NOT NULL,
  UNIQUE (chat_id, client_id)
);
CREATE INDEX messages_waiting ON messages (chat_id, ord) WHERE state = 'queued';
CREATE TABLE turns (
  id TEXT PRIMARY KEY, chat_id TEXT NOT NULL REFERENCES chats (id), agent TEXT NOT NULL,
  state TEXT NOT NULL,                     -- starting | running | finished
  outcome TEXT, stop INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
);
CREATE INDEX turns_open ON turns (chat_id) WHERE state != 'finished';
CREATE TABLE runs (                         -- one process of a CLI with its `run_dir`
  id TEXT PRIMARY KEY, chat_id TEXT NOT NULL REFERENCES chats (id), agent TEXT NOT NULL, native_id TEXT,
  n INTEGER NOT NULL DEFAULT 0,             -- the last event of the host that is in the journal
  reread INTEGER NOT NULL DEFAULT 0,        -- from here the text that was being written can be built again
  closed INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
);
CREATE INDEX runs_by_chat ON runs (chat_id, created_at);
CREATE TABLE limits (agent TEXT PRIMARY KEY, windows TEXT NOT NULL);
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TRIGGER journal_is_not_changed BEFORE UPDATE ON events
  BEGIN SELECT RAISE (ABORT, 'the journal is append-only'); END;
CREATE TRIGGER journal_is_not_shortened BEFORE DELETE ON events
  WHEN NOT EXISTS (SELECT 1 FROM chats WHERE id = OLD.chat_id AND purging = 1)
  BEGIN SELECT RAISE (ABORT, 'the journal is append-only'); END;
"""
LATER = {
    2: """
CREATE TABLE permissions (
  id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, turn_id TEXT, run_id TEXT NOT NULL, facts TEXT NOT NULL, risk TEXT,
  state TEXT NOT NULL,                      -- open | answered | closed
  allow INTEGER NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '', by TEXT,
  sent INTEGER NOT NULL DEFAULT 0           -- the host has the answer
);
CREATE INDEX permissions_open ON permissions (chat_id) WHERE state = 'open';
CREATE TABLE grants (                       -- «Всегда для этого проекта»
  project_id TEXT NOT NULL REFERENCES projects (id), key TEXT NOT NULL, created_at TEXT NOT NULL,
  PRIMARY KEY (project_id, key)
);
CREATE TABLE redefined (                    -- files with commands that the agent of a chat has changed
  chat_id TEXT NOT NULL, path TEXT NOT NULL, PRIMARY KEY (chat_id, path)
);
""",
    3: """
ALTER TABLE turns ADD COLUMN before TEXT;            -- the files as they were, a tree in the store of snapshots
ALTER TABLE turns ADD COLUMN after TEXT;
ALTER TABLE turns ADD COLUMN undone INTEGER NOT NULL DEFAULT 0;
ALTER TABLE messages ADD COLUMN prefix TEXT;         -- what the agent has to know besides the words of the user
ALTER TABLE chats ADD COLUMN pending TEXT;           -- becomes the prefix of the next message
ALTER TABLE chats ADD COLUMN auto_base TEXT;         -- limits of this agent at the moment NEXUS switched to it by itself
ALTER TABLE projects ADD COLUMN reminded_on TEXT;
ALTER TABLE limits ADD COLUMN blocked TEXT;          -- until when the agent refuses, '' if it did not say
""",
}
"""What every version has added. An old database takes the same steps as a new one."""

Row = dict[str, Any]
Event = dict[str, Any]


class Tx:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection
        self.events: list[Event] = []

    def run(self, sql: str, *values: Any) -> int:
        return self.connection.execute(sql, values).rowcount

    def all(self, sql: str, *values: Any) -> list[Row]:
        return [dict(row) for row in self.connection.execute(sql, values)]

    def one(self, sql: str, *values: Any) -> Row | None:
        row = self.connection.execute(sql, values).fetchone()
        return dict(row) if row else None

    def value(self, sql: str, *values: Any) -> Any:
        row = self.connection.execute(sql, values).fetchone()
        return row[0] if row else None

    def event(
        self, type: str, data: Row, *, chat_id: str | None = None, turn_id: str | None = None, at: str | None = None
    ) -> Event:
        at = at or now()
        cursor = self.connection.execute(
            "INSERT INTO events (chat_id, turn_id, at, type, data) VALUES (?, ?, ?, ?, ?)",
            (chat_id, turn_id, at, type, json.dumps(data, ensure_ascii=False)),
        )
        entry = {
            "seq": cursor.lastrowid, "chat_id": chat_id, "turn_id": turn_id, "at": at, "type": type, "data": data,
        }  # fmt: skip
        self.events.append(entry)
        return entry


class Store:
    def __init__(self, path: Path) -> None:
        self.listeners: list[Callable[[Sequence[Event]], None]] = []
        self.connection = sqlite3.connect(path, isolation_level=None)
        self.connection.row_factory = sqlite3.Row
        for pragma in ("journal_mode = WAL", "synchronous = FULL", "foreign_keys = ON", "busy_timeout = 5000"):
            self.connection.execute(f"PRAGMA {pragma}")
        found = self.connection.execute("PRAGMA user_version").fetchone()[0]
        if found > SCHEMA_VERSION:
            raise AppError(500, "database_newer", "Эти чаты сохранила более новая версия NEXUS. Обновите программу.")
        if 0 < found < SCHEMA_VERSION:
            with contextlib.closing(sqlite3.connect(path.with_name(f"{path.stem}.v{found}.bak"))) as copy:
                self.connection.backup(copy)
        if found == 0:
            self.connection.executescript(f"BEGIN; {SCHEMA} PRAGMA user_version = 1; COMMIT;")
        for version in range(max(found, 1) + 1, SCHEMA_VERSION + 1):
            self.connection.executescript(f"BEGIN; {LATER[version]} PRAGMA user_version = {version}; COMMIT;")

    @contextmanager
    def write(self) -> Iterator[Tx]:
        """Everything or nothing. Listeners hear about the new events only after they are on the disk."""
        self.connection.execute("BEGIN IMMEDIATE")
        tx = Tx(self.connection)
        try:
            yield tx
            self.connection.execute("COMMIT")
        except BaseException:
            if self.connection.in_transaction:
                self.connection.execute("ROLLBACK")
            raise
        if tx.events:
            for listener in self.listeners:
                listener(tx.events)

    @property
    def read(self) -> Tx:
        return Tx(self.connection)

    def last_seq(self) -> int:
        # Not max(seq): a chat that was purged must not make the counter go back.
        return int(self.read.value("SELECT seq FROM sqlite_sequence WHERE name = 'events'") or 0)

    def events_after(self, seq: int, limit: int) -> list[Event]:
        return [_entry(r) for r in self.read.all("SELECT * FROM events WHERE seq > ? ORDER BY seq LIMIT ?", seq, limit)]

    def events_before(self, chat_id: str, seq: int | None, limit: int) -> tuple[list[Event], bool]:
        rows = self.read.all(
            "SELECT * FROM events WHERE chat_id = ? AND seq < ? ORDER BY seq DESC LIMIT ?",
            chat_id, seq if seq is not None else 2**63 - 1, limit + 1,
        )  # fmt: skip
        return [_entry(row) for row in reversed(rows[:limit])], len(rows) > limit

    def close(self) -> None:
        self.connection.close()


def _entry(row: Row) -> Event:
    return {**row, "data": json.loads(row["data"])}
