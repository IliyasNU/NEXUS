"""Hours of NEXUS: agents that fail in every way, a user who interferes, and a daemon that is killed now and then.

    uv run python tests/soak.py MINUTES [DIRECTORY]

Prints a line every minute and in the end what went wrong. Nothing may be lost, stuck or left over.
"""

from __future__ import annotations

import contextlib
import itertools
import os
import random
import signal
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any

from lab import Lab
from nexus import db, demo
from nexus.runner.shim import marked_processes
from nexus.util import NexusError, age_seconds

AGENTS = ("ada", "bob", "cyd", "dan", "eve")
KEYS = ("base", "left", "right", "other", "top")
FOLLOWUPS = [f"{kind}-{n}" for kind in ("change", "fix") for n in range(1, 9)]
STUCK = 240.0
SETTINGS = {
    "NEXUS_TICK_INTERVAL": "0.3", "NEXUS_CHECKPOINT_INTERVAL": "2", "NEXUS_IDLE_TIMEOUT": "8", "NEXUS_STOP_GRACE": "1",
    "NEXUS_UNKNOWN_RESET_BACKOFF": "10", "NEXUS_MAX_PARALLEL_RUNS": "4",
}  # fmt: skip


def graph(number: int) -> dict[str, Any]:
    """A diamond whose middle tasks all write into the same file, so that they collide."""

    def task(key: str, *after: str, **more: Any) -> dict[str, Any]:
        checks = [{"id": "own", "run": f"test -s {key}.txt"}, {"id": "shared", "run": f"grep -q {key} shared.txt"}]
        criteria = [{"id": c["id"], "text": f"{c['id']} of {key}", "check": c["id"]} for c in checks]
        return {"key": key, "title": key, "depends_on": after, "checks": checks, "criteria": criteria, **more}

    middle = [task(key, "base", review=chance.random() < 0.3) for key in KEYS[1:4]]
    checks = [{"id": key, "run": f"grep -q {key} shared.txt"} for key in KEYS]
    return {"title": f"Graph {number}", "tasks": [task("base"), *middle, task("top", *KEYS[1:4])], "checks": checks}


class Soak:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.lab = Lab(root / "home", f"sqlite:///{root / 'nexus.db'}")
        self.problems: Counter[str] = Counter()
        self.daemon: subprocess.Popen[bytes] | None = None
        self.lives = self.created = 0
        self.expected: dict[str, set[str]] = {}
        for name in AGENTS:
            self.lab.agent(name)
        self.projects = [self.lab.nexus.add_project(self.repository(name)) for name in ("graphs", "todos")]

    def repository(self, name: str) -> Path:
        path = self.root / name
        path.mkdir()
        for command in ("init -q -b main", "config user.name Dana", "config user.email dana@example.com",
                        "commit -q --allow-empty -m start"):  # fmt: skip
            subprocess.run(["git", *command.split()], cwd=path, check=True)
        return path

    # -- the daemon --------------------------------------------------------------------------

    def start(self) -> None:
        where = {"NEXUS_HOME": str(self.lab.config.home), "NEXUS_DATABASE_URL": self.lab.store.url}
        env = {**os.environ, **SETTINGS, **where}
        with open(self.root / "daemon.log", "ab") as log:
            self.daemon = subprocess.Popen([sys.executable, "-m", "nexus", "engine"], env=env, stdout=log, stderr=log)
        self.lives += 1

    def stop(self, how: signal.Signals) -> None:
        assert self.daemon
        if self.daemon.poll() is not None:
            self.problems[f"the daemon ended by itself: {self.daemon.returncode}"] += 1
            return
        self.daemon.send_signal(how)
        self.daemon.wait(60)

    # -- everybody else ----------------------------------------------------------------------

    def upset_an_agent(self) -> None:
        behaviour: dict[str, Any] = {"delay": chance.uniform(0.05, 1.0), "resets_in": chance.uniform(3, 15)}
        # Whoever comes after others has to keep what those wrote, which this simulated agent can only do by heart.
        everything = "".join(f"{key}\n" for key in KEYS)
        files = {key: {f"{key}.txt": f"{key}\n", "shared.txt": f"base\n{key}\n"} for key in KEYS[1:4]}
        files["base"] = {"base.txt": "base\n", "shared.txt": "base\n"}
        files["top"] = {"top.txt": "top\n", "shared.txt": everything}
        files |= {key: {"changes.txt": key, "shared.txt": everything} for key in FOLLOWUPS}
        behaviour["files"] = files
        if chance.random() < 0.6:
            how = chance.choice(("quota", "crash", "hang", "fail"))
            behaviour["stop"] = {"after": chance.randint(0, 2), "how": how}
        if chance.random() < 0.2:
            behaviour["verdicts"] = ["request_changes", "approve"]
        behaviour["silent"] = chance.random() < 0.1
        self.lab.nexus.update_agent(chance.choice(AGENTS), config={"behaviour": behaviour})

    def decide(self) -> None:
        for approval in self.lab.rows(db.approvals, db.approvals.c.state == "pending"):
            sure = 1.0 if approval["kind"] in ("plan", "blocked") else 0.85
            self.lab.nexus.decide(approval["id"], chance.random() < sure, "simulated wish")

    def interfere(self) -> None:
        nexus, active = self.lab.nexus, db.objectives.c.state == "active"
        objectives = self.lab.rows(db.objectives, active)
        tasks = self.lab.rows(db.tasks, db.tasks.c.state.in_(("ready", "running", "verifying", "reviewing")))
        runs = [r for r in self.lab.runs() if r["state"] == "running"]
        if objectives and chance.random() < 0.10:
            nexus.set_held("objective", chance.choice(objectives)["id"], True)
        for held in objectives:
            if held["held"] and chance.random() < 0.3:
                nexus.set_held("objective", held["id"], False)
        if tasks and chance.random() < 0.10:
            nexus.reassign_task(chance.choice(tasks)["id"], chance.choice((None, *AGENTS)))
        if runs and chance.random() < 0.10:
            nexus.simulate_quota(chance.choice(runs)["id"])
        if objectives and chance.random() < 0.01:
            nexus.cancel_objective(chance.choice(objectives)["id"])
        for name in AGENTS:
            nexus.mark_pool_available(f"pool-{name}") if chance.random() < 0.02 else None

    def supply(self) -> None:
        final = ("accepted", "cancelled")
        while len([o for o in self.lab.rows(db.objectives) if o["state"] not in final]) < 3:
            self.created += 1
            project, spec = (self.projects[0], graph(self.created))
            if self.created % 3 == 0:
                project, spec = self.projects[1], demo.objective()
            self.lab.nexus.create_objective(project["id"], spec)

    # -- what must hold ----------------------------------------------------------------------

    def inspect(self) -> None:
        for event in self.lab.events("engine.error"):
            self.problems[f"engine error: {event['data']['error'][:200]}"] += 1
        with self.lab.store.write() as tx:
            tx.connection.execute(db.events.delete().where(db.events.c.type == "engine.error"))
        for run in self.lab.rows(db.runs, db.runs.c.state != "finished"):
            if age_seconds(run["created_at"]) > STUCK:
                self.problems[f"run {run['id']} ({run['kind']}) has not ended"] += 1
        for o in self.lab.rows(db.objectives, db.objectives.c.state.not_in(("accepted", "cancelled"))):
            latest = max([o["updated_at"], *(e["ts"] for e in self.recent(o["id"]))])
            if not o["held"] and age_seconds(latest) > STUCK:
                self.problems[f"objective {o['id']} ({o['state']}) is stuck"] += 1

    def recent(self, objective_id: str) -> list[dict[str, Any]]:
        with self.lab.store.read() as tx:
            e = db.events.c
            return tx.find(db.events, e.objective_id == objective_id, order=e.id.desc(), limit=1)

    def results(self) -> None:
        """At the end: every accepted objective is complete, and nothing is broken or left running."""
        repositories = {p["id"]: Path(p["repo_path"]) for p in self.projects}
        for o in self.lab.rows(db.objectives, db.objectives.c.state == "accepted"):
            repo = repositories[o["project_id"]]
            show = ["git", "show", f"{o['published_branch']}:shared.txt"]
            if o["title"].startswith("Graph"):
                text = subprocess.run(show, cwd=repo, capture_output=True, text=True, check=False).stdout
                t = db.tasks.c
                done = {x["key"] for x in self.lab.rows(db.tasks, t.objective_id == o["id"], t.state == "done")}
                if missing := {k for k in KEYS if k in done and k not in text}:
                    self.problems[f"{o['id']}: lost {sorted(missing)}"] += 1
            for points in self.lines_of(o["id"]):
                if any(b["parent_sha"] != a["commit_sha"] for a, b in itertools.pairwise(points)):
                    self.problems[f"{o['id']}: the checkpoints of a run do not follow each other"] += 1
        for run in self.lab.rows(db.runs, db.runs.c.state == "finished"):
            if marked_processes(run["id"]):
                self.problems[f"processes of {run['id']} are still there"] += 1
        for path in (*repositories.values(), *self.lab.config.hubs.iterdir()):
            checked = subprocess.run(["git", "fsck", "--full"], cwd=path, capture_output=True, text=True, check=False)
            if checked.returncode or "missing" in checked.stderr + checked.stdout:
                self.problems[f"git fsck: {checked.stderr[-200:]}"] += 1

    def lines_of(self, objective_id: str) -> list[list[dict[str, Any]]]:
        found: dict[str, list[dict[str, Any]]] = {}
        runs = {r["id"] for r in self.lab.rows(db.runs, db.runs.c.objective_id == objective_id)}
        for point in self.lab.rows(db.checkpoints, db.checkpoints.c.run_id.in_(runs), order=db.checkpoints.c.seq):
            found.setdefault(point["run_id"], []).append(point)
        return list(found.values())

    def line(self, minutes: float) -> str:
        states = Counter(o["state"] for o in self.lab.rows(db.objectives))
        outcomes = Counter(r["outcome"] or r["state"] for r in self.lab.runs())
        memory = descriptors = threads = 0
        if self.daemon and self.daemon.poll() is None:
            proc = Path(f"/proc/{self.daemon.pid}")
            memory = int((proc / "statm").read_text().split()[1]) * 4 // 1024
            descriptors, threads = len(list((proc / "fd").iterdir())), len(list((proc / "task").iterdir()))
        disk = subprocess.run(["du", "-sm", str(self.root)], capture_output=True, text=True, check=False).stdout
        database = sum(p.stat().st_size for p in self.root.glob("nexus.db*")) >> 20
        return (
            f"{minutes:5.0f} min  objectives {dict(states)}  work {dict(outcomes)}  lives {self.lives}  "
            f"{memory} MB, {descriptors} fd, {threads} threads  db {database} MB  disk {disk.split()[0]} MB  "
            f"problems {sum(self.problems.values())}"
        )

    def run(self, minutes: float) -> bool:
        begun = time.monotonic()
        end, told, death = begun + minutes * 60, begun, begun + chance.uniform(60, 180)
        for _ in range(40):
            self.upset_an_agent()
        self.start()
        while time.monotonic() < end:
            time.sleep(1)
            for step in (self.supply, self.decide, self.interfere, self.upset_an_agent):
                with contextlib.suppress(NexusError):  # it changed at the same moment, and the user would be told
                    step()
                    pass  # it changed at the same moment, which the user would be told
            if time.monotonic() > death:
                self.stop(chance.choice((signal.SIGKILL, signal.SIGTERM)))
                self.start()
                death = time.monotonic() + chance.uniform(60, 240)
            if time.monotonic() - told > 60:
                told = time.monotonic()
                self.inspect()
                print(self.line((told - begun) / 60), flush=True)
        for o in self.lab.rows(db.objectives):
            if o["state"] not in ("accepted", "cancelled"):
                self.lab.nexus.cancel_objective(o["id"])
        time.sleep(20)
        self.inspect()
        self.results()
        print(self.line(minutes), *(f"  {n} x {problem}" for problem, n in self.problems.items()), sep="\n", flush=True)
        self.stop(signal.SIGTERM)
        return not self.problems


if __name__ == "__main__":
    chance = random.Random(int(os.environ.get("SEED", "1")))
    where = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(tempfile.mkdtemp(prefix="nexus-soak-"))
    where.mkdir(parents=True, exist_ok=True)
    sys.exit(0 if Soak(where.resolve()).run(float(sys.argv[1])) else 1)
