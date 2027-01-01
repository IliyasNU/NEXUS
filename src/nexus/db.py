"""Schema and transactions.

All state changes are short read-check-write transactions, and only one writer runs at a time
on both backends (ADR 0002). Guards can therefore be ordinary Python, and event ids are
strictly ordered.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    Connection,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
    event,
    insert,
    inspect,
    select,
    text,
    update,
)

from .config import Config
from .util import NexusError, NotFound, now

SCHEMA_VERSION = 4
UPGRADES = {
    2: ["ALTER TABLE objectives ADD COLUMN note JSON"],
    3: [f"ALTER TABLE {table} ADD COLUMN removed BOOLEAN NOT NULL DEFAULT FALSE" for table in ("agents", "pools")],
    4: [],  # conversations
}
"""What turns a database of the version before into this one. New tables are created by themselves."""
Row = dict[str, Any]

metadata = MetaData()


def _table(name: str, *columns: Any) -> Table:
    return Table(name, metadata, Column("id", String, primary_key=True), *columns)


def _ref(name: str, target: str, *, null: bool = False) -> Column[str]:
    return Column(name, String, ForeignKey(f"{target}.id"), nullable=null, index=True)


meta = Table("meta", metadata, Column("key", String, primary_key=True), Column("value", Text, nullable=False))

projects = _table(
    "projects",
    Column("name", String, nullable=False, unique=True),
    Column("repo_path", String, nullable=False, unique=True),
    Column("default_branch", String, nullable=False),
    Column("settings", JSON, nullable=False),
    Column("created_at", String, nullable=False),
)

pools = _table(
    "pools",
    Column("provider", String, nullable=False),
    Column("label", String, nullable=False),
    Column("billing", String, nullable=False),  # subscription | api | none
    Column("authorized_usd", Float, nullable=False, default=0.0),
    Column("spent_usd", Float, nullable=False, default=0.0),
    Column("state", String, nullable=False, default="unknown"),  # unknown | available | exhausted
    Column("reason", Text),
    Column("resets_at", String),
    Column("reset_source", String),  # reported | assumed
    Column("windows", JSON, nullable=False, default=list),
    Column("observed_at", String),
    Column("removed", Boolean, nullable=False, default=False),  # the history still refers to it
    Column("created_at", String, nullable=False),
)

agents = _table(
    "agents",
    Column("name", String, nullable=False),
    Column("adapter", String, nullable=False),
    _ref("pool_id", "pools"),
    Column("capabilities", JSON, nullable=False),
    Column("config", JSON, nullable=False),
    Column("enabled", Boolean, nullable=False, default=True),
    Column("removed", Boolean, nullable=False, default=False),  # the history still refers to it
    Column("max_parallel", Integer, nullable=False, default=1),
    Column("priority", Integer, nullable=False, default=0),
    Column("health", String, nullable=False, default="unknown"),  # unknown | ready | unavailable
    Column("health_detail", Text),
    Column("version", String),
    Column("probed_at", String),
    Column("created_at", String, nullable=False),
)

objectives = _table(
    "objectives",
    _ref("project_id", "projects"),
    Column("title", String, nullable=False),
    Column("description", Text, nullable=False),
    # planning | plan_review | active | verifying | acceptance | accepted | blocked | cancelled
    Column("state", String, nullable=False),
    Column("held", Boolean, nullable=False, default=False),
    Column("autonomy", String, nullable=False),  # manual | supervised | autonomous
    Column("checks", JSON, nullable=False),
    Column("protected", JSON, nullable=False, default=dict),  # check files owned by NEXUS: path -> sha256
    Column("base_commit", String, nullable=False),
    Column("head_commit", String, nullable=False),
    Column("published_branch", String),
    Column("note", JSON),  # why it waits: {"code": ...}, as for tasks
    Column("created_at", String, nullable=False),
    Column("updated_at", String, nullable=False),
)

tasks = _table(
    "tasks",
    _ref("objective_id", "objectives"),
    Column("key", String, nullable=False),
    Column("title", String, nullable=False),
    Column("description", Text, nullable=False),
    # draft | pending | ready | running | verifying | reviewing | integrating | done | blocked | cancelled
    Column("state", String, nullable=False),
    Column("held", Boolean, nullable=False, default=False),
    Column("needs", JSON, nullable=False),
    Column("criteria", JSON, nullable=False),
    Column("checks", JSON, nullable=False),
    Column("paths", JSON, nullable=False),
    Column("priority", Integer, nullable=False, default=0),
    Column("review", Boolean, nullable=False, default=True),
    Column("pinned_agent", String),
    Column("base_commit", String),
    Column("head_commit", String),
    Column("merge_parent", String),  # integration head whose conflicts the next run must resolve
    Column("result_commit", String),
    Column("failures", Integer, nullable=False, default=0),
    Column("continuations", Integer, nullable=False, default=0),
    Column("note", JSON),  # why the task is waiting or blocked: {"code": ..., ...}
    Column("feedback", JSON, nullable=False, default=dict),  # what the next run has to fix
    Column("created_at", String, nullable=False),
    Column("updated_at", String, nullable=False),
    Column("finished_at", String),
)
Index("uq_task_key", tasks.c.objective_id, tasks.c.key, unique=True)

task_deps = Table(
    "task_deps",
    metadata,
    Column("task_id", String, ForeignKey("tasks.id"), primary_key=True),
    Column("depends_on", String, ForeignKey("tasks.id"), primary_key=True),
)

runs = _table(
    "runs",
    _ref("project_id", "projects"),
    _ref("objective_id", "objectives"),
    _ref("task_id", "tasks", null=True),
    Column("kind", String, nullable=False),  # work | verify | review | plan
    Column("purpose", String, nullable=False, default=""),  # verify: task | merge | objective
    Column("seq", Integer, nullable=False),
    _ref("agent_id", "agents", null=True),
    _ref("pool_id", "pools", null=True),
    Column("executor", String, nullable=False),  # supervised | external
    Column("state", String, nullable=False),  # created | running | finished
    Column("outcome", String),
    Column("stop_intent", String),  # pause | cancel | reassign | quota | billing | simulated_quota
    Column("start_commit", String),
    Column("end_commit", String),
    Column("workspace", String),
    Column("session_ref", String),
    Column("signals", JSON, nullable=False, default=dict),
    Column("usage", JSON, nullable=False, default=dict),
    Column("summary", Text),
    Column("error", Text),
    Column("out_offset", Integer, nullable=False, default=0),
    Column("err_offset", Integer, nullable=False, default=0),
    Column("event_seq", Integer, nullable=False, default=0),
    Column("lease_until", String),
    Column("created_at", String, nullable=False),
    Column("started_at", String),
    Column("finished_at", String),
)
# The database itself refuses a second active run of the same kind for a task.
Index(
    "uq_active_run",
    runs.c.task_id,
    runs.c.kind,
    unique=True,
    sqlite_where=runs.c.state != "finished",
    postgresql_where=runs.c.state != "finished",
)

run_events = Table(
    "run_events",
    metadata,
    Column("run_id", String, ForeignKey("runs.id"), primary_key=True),
    Column("seq", Integer, primary_key=True),
    Column("ts", String, nullable=False),
    Column("kind", String, nullable=False),
    Column("text", Text, nullable=False),
    Column("data", JSON, nullable=False),
)

checkpoints = _table(
    "checkpoints",
    _ref("task_id", "tasks"),
    _ref("run_id", "runs"),
    Column("seq", Integer, nullable=False),
    Column("commit_sha", String, nullable=False),
    Column("tree_sha", String, nullable=False),
    Column("parent_sha", String, nullable=False),
    Column("reason", String, nullable=False),  # interval | run_end
    Column("stats", JSON, nullable=False),
    Column("progress", JSON, nullable=False),
    Column("created_at", String, nullable=False),
)

handoffs = _table(
    "handoffs",
    _ref("task_id", "tasks"),
    _ref("from_run_id", "runs", null=True),
    _ref("to_run_id", "runs"),
    Column("reason", String, nullable=False),
    Column("commit_sha", String, nullable=False),
    Column("packet", JSON, nullable=False),
    Column("sha256", String, nullable=False),
    Column("created_at", String, nullable=False),
)

verifications = _table(
    "verifications",
    _ref("objective_id", "objectives"),
    _ref("task_id", "tasks", null=True),
    _ref("run_id", "runs"),
    Column("purpose", String, nullable=False),
    Column("commit_sha", String, nullable=False),
    Column("tree_sha", String, nullable=False),
    Column("passed", Boolean, nullable=False),
    Column("results", JSON, nullable=False),
    Column("created_at", String, nullable=False),
)

reviews = _table(
    "reviews",
    _ref("task_id", "tasks"),
    _ref("run_id", "runs", null=True),
    Column("reviewer", String, nullable=False),
    Column("independence", String, nullable=False),  # human | other_provider | same_provider
    Column("commit_sha", String, nullable=False),
    Column("verdict", String, nullable=False),  # approve | request_changes
    Column("summary", Text, nullable=False),
    Column("findings", JSON, nullable=False),
    Column("created_at", String, nullable=False),
)

memory = _table(
    "memory",
    _ref("project_id", "projects"),
    _ref("objective_id", "objectives", null=True),
    _ref("task_id", "tasks", null=True),
    _ref("run_id", "runs", null=True),
    Column("kind", String, nullable=False),  # decision | constraint | convention | risk | note
    Column("text", Text, nullable=False),
    Column("author", String, nullable=False),  # "human" or an agent id
    Column("status", String, nullable=False),  # active | retired
    Column("fingerprint", String, nullable=False),
    Column("created_at", String, nullable=False),
    Column("updated_at", String, nullable=False),
)
Index("uq_memory", memory.c.project_id, memory.c.fingerprint, unique=True)

approvals = _table(
    "approvals",
    Column("kind", String, nullable=False),  # plan | review | accept | spend | blocked
    _ref("project_id", "projects", null=True),
    _ref("objective_id", "objectives", null=True),
    _ref("task_id", "tasks", null=True),
    Column("subject", String, nullable=False),
    Column("title", Text, nullable=False),
    Column("detail", JSON, nullable=False),
    Column("state", String, nullable=False),  # pending | approved | rejected | withdrawn
    Column("comment", Text),
    Column("decided_by", String),
    Column("created_at", String, nullable=False),
    Column("decided_at", String),
)
Index(
    "uq_pending_approval",
    approvals.c.kind,
    approvals.c.subject,
    unique=True,
    sqlite_where=approvals.c.state == "pending",
    postgresql_where=approvals.c.state == "pending",
)

chats = _table(
    "chats",
    _ref("project_id", "projects"),
    Column("title", String, nullable=False),
    Column("agent_id", String),  # whom the user has chosen. Without one, NEXUS chooses
    Column("created_at", String, nullable=False),
    Column("updated_at", String, nullable=False),
)

chat_messages = _table(
    "chat_messages",
    _ref("chat_id", "chats"),
    Column("seq", Integer, nullable=False),
    Column("role", String, nullable=False),  # user | agent
    Column("text", Text, nullable=False),
    Column("created_at", String, nullable=False),
    # An answer is a process as well. These columns mean the same as in `runs`.
    _ref("project_id", "projects", null=True),
    _ref("agent_id", "agents", null=True),
    _ref("pool_id", "pools", null=True),
    Column("state", String, nullable=False),  # created | running | finished
    Column("outcome", String),
    Column("stop_intent", String),
    Column("signals", JSON, nullable=False, default=dict),
    Column("steps", JSON, nullable=False, default=list),  # what the agent did on the way to the answer
    Column("usage", JSON, nullable=False, default=dict),
    Column("error", Text),
    Column("out_offset", Integer, nullable=False, default=0),
    Column("err_offset", Integer, nullable=False, default=0),
    Column("event_seq", Integer, nullable=False, default=0),
    Column("started_at", String),
    Column("finished_at", String),
    Column("proposal", JSON),  # an objective the agent suggests
    _ref("objective_id", "objectives", null=True),  # what became of it
)
Index("uq_chat_seq", chat_messages.c.chat_id, chat_messages.c.seq, unique=True)
Index(
    "uq_active_answer",
    chat_messages.c.chat_id,
    unique=True,
    sqlite_where=chat_messages.c.state != "finished",
    postgresql_where=chat_messages.c.state != "finished",
)

events = Table(
    "events",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("ts", String, nullable=False),
    Column("type", String, nullable=False),
    Column("actor", String, nullable=False),
    Column("project_id", String, index=True),
    Column("objective_id", String, index=True),
    Column("task_id", String, index=True),
    Column("run_id", String, index=True),
    Column("data", JSON, nullable=False),
    sqlite_autoincrement=True,
)


def storable(value: Any) -> Any:
    """Make text from outside fit both databases.

    CLIs cut strings in the middle of a character (a lone surrogate) and print NUL bytes. Neither can
    always be stored, and a row that cannot be written would be retried forever.
    """
    if isinstance(value, str):
        return value.replace("\0", "\ufffd").encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    if isinstance(value, dict):
        return {storable(k): storable(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [storable(v) for v in value]
    return value


class Tx:
    """One transaction. Rows are plain dictionaries."""

    def __init__(self, connection: Connection, config: Config | None = None) -> None:
        self.config = config
        self.connection = connection
        self.wrote_events = False

    def all(self, statement: Any) -> list[Row]:
        return [dict(row) for row in self.connection.execute(statement).mappings()]

    def first(self, statement: Any) -> Row | None:
        row = self.connection.execute(statement).mappings().first()
        return dict(row) if row else None

    def scalar(self, statement: Any) -> Any:
        return self.connection.execute(statement).scalar()

    def find(self, table: Table, *conditions: Any, order: Any = None, limit: int | None = None) -> list[Row]:
        statement = select(table).where(*conditions)
        if order is not None:
            statement = statement.order_by(*order) if isinstance(order, Sequence) else statement.order_by(order)
        return self.all(statement.limit(limit) if limit else statement)

    def maybe(self, table: Table, row_id: str | None) -> Row | None:
        return self.first(select(table).where(table.c.id == row_id)) if row_id else None

    def get(self, table: Table, row_id: str | None) -> Row:
        row = self.maybe(table, row_id)
        if row is None:
            raise NotFound("There is no {what} with id {id}", what=table.name.rstrip("s"), id=row_id)
        return row

    def insert(self, table: Table, **values: Any) -> Row:
        values = storable(values)
        self.connection.execute(insert(table).values(**values))
        return values

    def update(self, table: Table, row_id: str, **values: Any) -> None:
        if "updated_at" in table.c:
            values.setdefault("updated_at", now())
        self.connection.execute(update(table).where(table.c.id == row_id).values(**storable(values)))

    def event(
        self,
        kind: str,
        /,  # so that event data may have a key named "kind"
        *,
        actor: str = "nexus",
        project_id: str | None = None,
        objective_id: str | None = None,
        task_id: str | None = None,
        run_id: str | None = None,
        **data: Any,
    ) -> None:
        self.wrote_events = True
        self.connection.execute(
            insert(events).values(
                ts=now(),
                type=kind,
                actor=actor,
                project_id=project_id,
                objective_id=objective_id,
                task_id=task_id,
                run_id=run_id,
                data=storable(data),
            )
        )


class Store:
    def __init__(self, url: str, config: Config | None = None) -> None:
        self.config = config
        self.url = url
        self.sqlite = url.startswith("sqlite")
        if url.startswith("postgresql://"):
            url = url.replace("postgresql://", "postgresql+psycopg://", 1)
        args = {"check_same_thread": False, "timeout": 30} if self.sqlite else {}
        # No limit: every thread uses one connection for a moment, and none should wait for the others.
        self.engine = create_engine(url, connect_args=args, pool_pre_ping=not self.sqlite, max_overflow=-1)
        self._listeners: list[Callable[[], None]] = []
        self._lock = threading.Lock()
        if self.sqlite:
            event.listen(self.engine, "connect", _sqlite_connect)
            event.listen(self.engine, "begin", _sqlite_begin)
        self._migrate()

    def _migrate(self) -> None:
        version_row = select(meta.c.value).where(meta.c.key == "schema_version")
        if inspect(self.engine).has_table("meta"):
            with self.read() as tx:  # the usual case must not wait for whoever is writing
                if tx.scalar(version_row) == str(SCHEMA_VERSION):
                    return
        with self.write() as tx:
            metadata.create_all(tx.connection)
            found = tx.scalar(version_row)
            if found is None:
                tx.connection.execute(insert(meta).values(key="schema_version", value=str(SCHEMA_VERSION)))
                return
            if int(found) > SCHEMA_VERSION:
                raise NexusError(
                    "The database has schema version {found}, this NEXUS knows versions up to {known}. "
                    "Update NEXUS, or start with a new NEXUS_HOME.",
                    found=found, known=SCHEMA_VERSION,
                )  # fmt: skip
            for version in range(int(found) + 1, SCHEMA_VERSION + 1):
                for change in UPGRADES[version]:
                    tx.connection.execute(text(change))
            tx.connection.execute(update(meta).where(meta.c.key == "schema_version").values(value=str(SCHEMA_VERSION)))

    def on_events(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Call `listener` after each commit that wrote events. Returns an unsubscribe function."""
        with self._lock:
            self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @contextmanager
    def write(self) -> Iterator[Tx]:
        with self.engine.connect().execution_options(nexus_write=True) as connection, connection.begin():
            if not self.sqlite:
                connection.execute(text("SELECT pg_advisory_xact_lock(7301)"))
            tx = Tx(connection, self.config)
            yield tx
        if tx.wrote_events:
            for listener in list(self._listeners):
                listener()

    @contextmanager
    def read(self) -> Iterator[Tx]:
        with self.engine.connect() as connection, connection.begin():
            yield Tx(connection, self.config)

    def close(self) -> None:
        self.engine.dispose()


def _sqlite_connect(connection: Any, _record: Any) -> None:
    connection.isolation_level = None  # SQLAlchemy emits BEGIN below; the driver must not
    for pragma in ("journal_mode=WAL", "synchronous=FULL", "foreign_keys=ON", "busy_timeout=30000"):
        connection.execute(f"PRAGMA {pragma}")


def _sqlite_begin(connection: Connection) -> None:
    write = connection.get_execution_options().get("nexus_write")
    connection.exec_driver_sql("BEGIN IMMEDIATE" if write else "BEGIN")
