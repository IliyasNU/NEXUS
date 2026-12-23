"""Kill the daemon at every point between two durable effects, restart it, and compare the result.

The daemon is a real process that dies by SIGKILL, so nothing can be cleaned up or flushed.
"""

from __future__ import annotations

import itertools
import json
import os
import random
import signal
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

import pytest

from conftest import run_git
from lab import Lab
from nexus import db, demo, faults
from nexus.engine.engine import daemon_running
from nexus.util import Conflict, in_seconds

DAEMON = """
import sys, threading
from nexus import config
from nexus.engine.engine import Engine
from nexus.service import Nexus
Engine(Nexus(config.load(sys.argv[1]))).run_forever(threading.Event())
"""


def start_daemon(lab: Lab, fault: str | None = None) -> subprocess.Popen:
    env = {
        **os.environ,
        "NEXUS_DATABASE_URL": lab.config.database_url,
        "NEXUS_TICK_INTERVAL": "0.02",
        "NEXUS_CHECKPOINT_INTERVAL": "0.1",
        **({"NEXUS_FAULT": fault} if fault else {}),
    }
    return subprocess.Popen([sys.executable, "-c", DAEMON, str(lab.config.home)], env=env, stderr=subprocess.PIPE)


def wait_for(condition, process: subprocess.Popen, timeout: float = 40):
    deadline = time.monotonic() + timeout
    while not (value := condition()):
        assert process.poll() is None, f"the daemon stopped: {process.stderr.read().decode()[-3000:]}"
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)
    return value


@pytest.fixture
def scenario(tmp_path, database_url, user_repo):
    """Alpha stops after two of five items, beta has to finish. Every item done is written to a ledger."""
    lab = Lab(tmp_path / "home", database_url)
    ledger = tmp_path / "ledger" / "ledger.txt"
    ledger.parent.mkdir()
    lab.agent("alpha", stop={"after": 2, "how": "quota"}, priority=1, delay=0.15, ledger=str(ledger))
    lab.agent("beta", delay=0.15, ledger=str(ledger))
    project = lab.nexus.add_project(user_repo)
    objective = lab.nexus.create_objective(project["id"], demo.objective())
    return lab, objective["id"], ledger


def assert_flawless(lab: Lab, objective_id: str, ledger: Path, interruptions_allowed: int = 0) -> None:
    objective = lab.objective(objective_id)
    assert objective["state"] == "accepted", lab.describe()

    # The user got exactly one commit with a complete result.
    repo = Path(lab.rows(db.projects)[0]["repo_path"])
    assert run_git(repo, "rev-parse", objective["published_branch"]).strip() == objective["head_commit"]
    assert len(run_git(repo, "log", "--format=%H", f"main..{objective['published_branch']}").split()) == 1

    # No work item was done twice, and none was lost.
    done = Counter(line.split()[0] for line in ledger.read_text().splitlines())
    assert done == {f"todo/{item}": 1 for item in ("add", "list", "done", "delete", "persist")}

    # Every process was started once: a second supervisor would have appended a second session event.
    for run in lab.runs("work"):
        events = lab.rows(db.run_events, db.run_events.c.run_id == run["id"], order=db.run_events.c.seq)
        assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
        assert sum(e["kind"] == "session" for e in events) == 1
    assert [r["outcome"] for r in lab.runs("work")] == ["quota_exhausted", "completed"]

    # Checkpoints form one unbroken line.
    points = lab.rows(db.checkpoints)
    for before, after in itertools.pairwise(points):
        assert after["parent_sha"] == before["commit_sha"]
    assert not lab.events("engine.error"), lab.events("engine.error")


@pytest.mark.parametrize("point", [p for p in faults.POINTS if p != "lease.expired"])
def test_daemon_killed_at(point, scenario):
    lab, objective_id, ledger = scenario
    crashes = 0

    def accept():
        if approval := lab.approval("accept"):
            lab.nexus.decide(approval["id"], True)

    # First life: dies when it reaches the point.
    daemon = start_daemon(lab, fault=point)
    deadline = time.monotonic() + 40
    while daemon.poll() is None and time.monotonic() < deadline:
        accept()
        time.sleep(0.02)
    assert daemon.returncode == -signal.SIGKILL, daemon.stderr.read().decode()[-3000:]
    crashes += 1

    # Second life: carries on.
    daemon = start_daemon(lab)
    try:
        wait_for(lambda: accept() or lab.objective(objective_id)["state"] == "accepted", daemon)
    finally:
        daemon.kill()
        daemon.wait()
    assert_flawless(lab, objective_id, ledger)


def test_daemon_killed_when_an_external_agent_has_gone_silent(tmp_path, database_url, user_repo):
    """What it did so far is kept, it cannot hand in anything any more, and somebody else continues."""
    lab = Lab(tmp_path / "home", database_url)
    lab.nexus.add_pool("mcp", "mcp", "MCP", "none")
    lab.nexus.add_agent("desktop", "mcp", "mcp")
    lab.nexus.create_objective(lab.nexus.add_project(user_repo)["id"], demo.objective())
    lab.engine.tick()
    run = lab.nexus.claim_task("desktop", lab.task("todo")["id"])
    lab.run_until(lambda: lab.runs()[0]["state"] == "running")
    (Path(lab.runs()[0]["workspace"]) / "notes.txt").write_text("half done\n")
    with lab.store.write() as tx:
        tx.update(db.runs, run["id"], lease_until=in_seconds(-1))

    assert start_daemon(lab, fault="lease.expired").wait(20) == -signal.SIGKILL
    with pytest.raises(Conflict, match="expired"):
        lab.nexus.submit(run["id"], "desktop", "Sorry, too late")

    lab.agent("beta")
    daemon = start_daemon(lab)
    try:
        wait_for(lambda: lab.approval("accept"), daemon)
    finally:
        daemon.kill()
        daemon.wait()
    assert [(r["agent_id"], r["outcome"]) for r in lab.runs()] == [("desktop", "expired"), ("beta", "completed")]
    assert "notes.txt" in {c["path"] for c in lab.rows(db.handoffs)[1]["packet"]["workspace"]["changes"]}


def test_daemon_killed_again_and_again(scenario):
    """Agents keep working while the daemon dies every few hundred milliseconds."""
    lab, objective_id, ledger = scenario
    lives = 0
    chance = random.Random(20)
    while lab.objective(objective_id)["state"] != "accepted":
        daemon = start_daemon(lab)
        lives += 1
        assert lives < 80, lab.describe()
        wait_for(lambda: daemon_running(lab.config.home), daemon)  # its life starts when Python has started
        end = time.monotonic() + chance.uniform(0.02, 0.4)
        while time.monotonic() < end:
            if approval := lab.approval("accept"):
                lab.nexus.decide(approval["id"], True)
            time.sleep(0.02)
        daemon.kill()
        daemon.wait()
    assert lives > 3
    assert_flawless(lab, objective_id, ledger)


def test_only_one_daemon_per_home(scenario):
    lab, _, _ = scenario
    assert not daemon_running(lab.config.home)
    daemon = start_daemon(lab)
    try:
        wait_for(lambda: daemon_running(lab.config.home), daemon)
        second = start_daemon(lab)
        assert second.wait(20) == 1
        assert b"NEXUS is already running" in second.stderr.read()
    finally:
        daemon.kill()
        daemon.wait()


def test_agent_and_supervisor_killed_like_in_a_reboot(scenario):
    """Everything dies at once in the middle of the work. The files on disk are all that is left."""
    lab, _objective_id, ledger = scenario
    daemon = start_daemon(lab)
    wait_for(lambda: ledger.exists() and len(ledger.read_text().splitlines()) == 1, daemon)
    daemon.kill()
    daemon.wait()
    [run] = lab.runs("work")
    claim = json.loads((lab.config.runs / run["id"] / "claim").read_text())
    os.kill(claim["pid"], signal.SIGKILL)

    daemon = start_daemon(lab)
    try:
        wait_for(lambda: lab.approval("accept"), daemon)
    finally:
        daemon.kill()
        daemon.wait()
    outcomes = [r["outcome"] for r in lab.runs("work")]
    assert outcomes[0] == "interrupted"
    # What was finished before the crash was kept: nobody did it again.
    done = Counter(line.split()[0] for line in ledger.read_text().splitlines())
    assert done["todo/add"] == 1
