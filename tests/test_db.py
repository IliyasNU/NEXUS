from __future__ import annotations

import threading
import time

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from nexus import db
from nexus.db import Store
from nexus.util import NexusError, now


def seed(tx, key: str = "a"):
    if not tx.maybe(db.projects, "prj"):
        tx.insert(db.projects, id="prj", name="p", repo_path="/p", default_branch="main", settings={}, created_at=now())
        tx.insert(
            db.objectives, id="obj", project_id="prj", title="t", description="", state="active", held=False,
            autonomy="supervised", checks=[], base_commit="0", head_commit="0", created_at=now(), updated_at=now(),
        )  # fmt: skip
    tx.insert(
        db.tasks, id=f"tsk_{key}", objective_id="obj", key=key, title=key, description="", state="ready", held=False,
        needs=[], criteria=[], checks=[], paths=[], priority=0, review=True, failures=0, continuations=0, feedback={},
        created_at=now(), updated_at=now(),
    )  # fmt: skip


def run_row(run_id: str, state: str, kind: str = "work") -> dict:
    return dict(
        id=run_id, project_id="prj", objective_id="obj", task_id="tsk_a", kind=kind, purpose="", seq=1,
        executor="supervised", state=state, signals={}, usage={}, out_offset=0, err_offset=0, event_seq=0,
        created_at=now(),
    )  # fmt: skip


def test_failed_transaction_leaves_nothing(store):
    with pytest.raises(RuntimeError), store.write() as tx:
        seed(tx)
        tx.event("x")
        raise RuntimeError
    with store.read() as tx:
        assert tx.all(select(db.tasks)) == [] and tx.all(select(db.events)) == []


def test_database_refuses_a_second_active_run(store):
    with store.write() as tx:
        seed(tx)
        tx.insert(db.runs, **run_row("run_1", "running"))
        tx.insert(db.runs, **run_row("run_v", "running", kind="verify"))
    with pytest.raises(IntegrityError), store.write() as tx:
        tx.insert(db.runs, **run_row("run_2", "created"))
    with store.write() as tx:
        tx.update(db.runs, "run_1", state="finished")
        tx.insert(db.runs, **run_row("run_2", "created"))


def test_concurrent_read_check_write_never_loses_an_update(store):
    """Eight writers incrementing one counter: a lost update means a broken scheduler."""
    with store.write() as tx:
        seed(tx)
    errors = []

    def work():
        try:
            for _ in range(15):
                with store.write() as tx:
                    current = tx.get(db.tasks, "tsk_a")["failures"]
                    tx.update(db.tasks, "tsk_a", failures=current + 1)
                    tx.event("bump", n=current + 1)
        except Exception as error:
            errors.append(error)

    threads = [threading.Thread(target=work) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == []
    with store.read() as tx:
        assert tx.get(db.tasks, "tsk_a")["failures"] == 120
        order = [row["data"]["n"] for row in tx.find(db.events, order=db.events.c.id)]
        assert order == list(range(1, 121))  # event ids follow commit order


def test_listeners_hear_committed_events_only(store):
    calls = []
    unsubscribe = store.on_events(lambda: calls.append(1))
    with store.write() as tx:
        seed(tx)
    assert calls == []
    with store.write() as tx:
        tx.event("x")
    assert calls == [1]
    unsubscribe()
    with store.write() as tx:
        tx.event("x")
    assert calls == [1]


@pytest.mark.parametrize("version", [1, 2])
def test_a_database_of_an_earlier_version_is_brought_up_to_date(store, database_url, version):
    with store.write() as tx:
        seed(tx)
        tx.insert(db.pools, id="p", provider="x", label="P", billing="none", created_at=now())
        added = {1: ["objectives DROP COLUMN note"], 2: ["agents DROP COLUMN removed", "pools DROP COLUMN removed"]}
        for change in [change for since, changes in added.items() if since >= version for change in changes]:
            tx.connection.execute(text(f"ALTER TABLE {change}"))
        tx.connection.execute(db.meta.update().values(value=str(version)))
    again = Store(database_url)
    with again.write() as tx:
        assert [o["note"] for o in tx.find(db.objectives)] == [None]
        assert [p["removed"] for p in tx.find(db.pools)] == [False]
        assert tx.scalar(select(db.meta.c.value)) == str(db.SCHEMA_VERSION)
        tx.insert(db.pools, id="q", provider="x", label="Q", billing="none", created_at=now())
    again.close()


def test_opening_does_not_wait_for_a_writer(store, database_url):
    """Every command opens the database. `nexus status` must work while something large is being written."""
    with store.write():
        started = time.monotonic()
        Store(database_url).close()
        assert time.monotonic() - started < 5


def test_reopening_keeps_data_and_checks_the_version(store, database_url):
    with store.write() as tx:
        seed(tx)
    again = Store(database_url)
    with again.write() as tx:
        assert tx.scalar(select(func.count()).select_from(db.tasks)) == 1
        tx.connection.execute(db.meta.update().values(value="999"))
    again.close()
    with pytest.raises(NexusError, match="schema version 999"):
        Store(database_url)
