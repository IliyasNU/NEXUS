"""A small NEXUS installation for tests: real processes, real git, simulated agents."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from nexus import config, db
from nexus.db import Row
from nexus.engine.engine import Engine
from nexus.service import Nexus


class Lab:
    def __init__(self, home: Path, database_url: str, **settings: Any) -> None:
        self.config = config.load(
            home, **{"database_url": database_url, "tick_interval": 0.02, "stop_grace": 1.0, **settings}
        )
        self.nexus = Nexus(self.config)
        self.engine = Engine(self.nexus)
        self.store = self.nexus.store

    def agent(self, agent_id: str, provider: str = "", billing: str = "none", **options: Any) -> Row:
        """A simulated agent with a pool of its own. Unknown options describe its behaviour."""
        known = {k: options.pop(k) for k in ("capabilities", "priority", "max_parallel") if k in options}
        config = {"behaviour": options}
        if ledger := options.get("ledger"):
            config["writable"] = [str(Path(ledger).parent)]
        self.nexus.add_pool(f"pool-{agent_id}", provider or f"provider-{agent_id}", f"Pool of {agent_id}", billing)
        return self.nexus.add_agent(agent_id, "mock", f"pool-{agent_id}", config=config, **known)

    def run_until(self, done: Callable[[], Any], timeout: float = 20) -> Any:
        deadline = time.monotonic() + timeout
        while not (value := done()):
            if time.monotonic() > deadline:
                raise AssertionError(f"Timed out. State:\n{self.describe()}")
            self.engine.tick()
            time.sleep(0.01)
        return value

    def rows(self, table: Any, *conditions: Any, order: Any = None) -> list[Row]:
        if order is None:
            order = table.c.created_at if "created_at" in table.c else list(table.primary_key.columns)
        with self.store.read() as tx:
            return tx.find(table, *conditions, order=order)

    def objective(self, objective_id: str) -> Row:
        with self.store.read() as tx:
            return tx.get(db.objectives, objective_id)

    def task(self, key: str) -> Row:
        return self.rows(db.tasks, db.tasks.c.key == key)[0]

    def runs(self, kind: str = "work") -> list[Row]:
        return self.rows(db.runs, db.runs.c.kind == kind)

    def approval(self, kind: str) -> Row | None:
        found = self.rows(db.approvals, db.approvals.c.kind == kind, db.approvals.c.state == "pending")
        return found[0] if found else None

    def until_objective(self, objective_id: str, *states: str, timeout: float = 20) -> Row:
        return self.run_until(lambda: (o := self.objective(objective_id))["state"] in states and o, timeout)

    def events(self, *kinds: str) -> list[Row]:
        e = db.events.c
        return self.rows(db.events, *([e.type.in_(kinds)] if kinds else []), order=e.id)

    def describe(self) -> str:
        lines = [f"{o['id']} {o['state']}" for o in self.rows(db.objectives)]
        lines += [f"  {t['key']} {t['state']} {t['note']} {t['feedback']}" for t in self.rows(db.tasks)]
        lines += [f"  {r['kind']} {r['agent_id']} {r['state']} {r['outcome']} {r['error']}" for r in self.rows(db.runs)]
        lines += [f"  {e['type']} {e['data']}" for e in self.events()[-15:]]
        return "\n".join(lines)
