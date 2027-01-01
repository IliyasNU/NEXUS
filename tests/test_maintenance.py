"""Core maintenance: global pause, diagnostics, online backup, engine/shim/daemon fixes."""

from __future__ import annotations

import json
import sqlite3
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from lab import Lab
from nexus import chats, cli, db, queries
from nexus.api.app import create_app
from nexus.daemon import Daemon
from nexus.engine.engine import Engine
from nexus.runner.rundir import RunDir, Spec
from nexus.runner.shim import Supervisor
from nexus.service import Forbidden, Nexus, is_paused
from nexus.util import NexusError, in_seconds, new_id, now


@pytest.fixture
def lab(tmp_path, database_url):
    return Lab(tmp_path / "home", database_url)


@pytest.fixture
def api(lab):
    client = TestClient(create_app(lab.nexus), base_url="http://localhost:8787")
    client.headers["Authorization"] = f"Bearer {lab.config.token()}"
    return client


def test_global_pause_persists_across_restart_and_blocks_new_agent_runs(api, lab, user_repo):
    assert db.SCHEMA_VERSION == 4
    lab.agent("alpha", delay=30, capabilities=["work", "plan"])
    lab.agent("beta", recipe="files", files={"one": {"a.txt": "a\n"}}, capabilities=["work", "review", "plan"])
    project = lab.nexus.add_project(user_repo)

    # Objective 1: active work run that will be paused cleanly.
    work_obj = lab.nexus.create_objective(
        project["id"],
        {"title": "Work", "tasks": [{"key": "one", "title": "One", "agent": "alpha", "review": False}]},
    )
    lab.run_until(lambda: any(r["state"] == "running" for r in lab.runs("work")))

    # Non-human principals cannot pause globally.
    with pytest.raises(Forbidden):
        lab.nexus.set_paused(True, principal="agent:alpha")

    # Pause via API.
    paused_resp = api.post("/api/system/pause", json={})
    assert paused_resp.status_code == 200 and paused_resp.json() == {"ok": True, "paused": True}
    state = api.get("/api/state").json()
    assert state["system"]["paused"] is True
    assert state["system"]["errors_count"] == 0
    assert [e["type"] for e in lab.events("system.paused")] == ["system.paused"]

    # Active work run stops cleanly with outcome "paused" and task returns to ready.
    lab.run_until(lambda: lab.runs("work")[0]["state"] == "finished")
    assert lab.runs("work")[0]["outcome"] == "paused"
    assert lab.task("one")["state"] == "ready"

    # Add a planning objective and a task waiting for review while paused.
    plan_obj = lab.nexus.create_objective(project["id"], {"title": "Plan me"})
    review_obj = lab.nexus.create_objective(
        project["id"],
        {"title": "Review me", "tasks": [{"key": "rev", "title": "Rev", "review": True}]},
    )
    verify_obj = lab.nexus.create_objective(
        project["id"],
        {
            "title": "Verify me",
            "tasks": [{"key": "ver", "title": "Ver", "checks": [{"id": "c1", "run": "true"}], "review": False}],
        },
    )
    with lab.store.write() as tx:
        rev_task = tx.find(db.tasks, db.tasks.c.objective_id == review_obj["id"])[0]
        tx.update(
            db.tasks,
            rev_task["id"],
            state="reviewing",
            base_commit=review_obj["base_commit"],
            head_commit=review_obj["head_commit"],
        )
        ver_task = tx.find(db.tasks, db.tasks.c.objective_id == verify_obj["id"])[0]
        tx.update(
            db.tasks,
            ver_task["id"],
            state="verifying",
            base_commit=verify_obj["base_commit"],
            head_commit=verify_obj["head_commit"],
        )
        # Need a finished work run so _after_task_check has a last work run.
        tx.insert(
            db.runs,
            id=new_id("run"),
            project_id=project["id"],
            objective_id=verify_obj["id"],
            task_id=ver_task["id"],
            kind="work",
            purpose="",
            seq=1,
            agent_id="beta",
            pool_id="pool-beta",
            executor="supervised",
            state="finished",
            outcome="completed",
            start_commit=verify_obj["head_commit"],
            end_commit=verify_obj["head_commit"],
            signals={},
            usage={},
            out_offset=0,
            err_offset=0,
            event_seq=0,
            created_at=now(),
            finished_at=now(),
        )

    # Simulate restart with fresh Nexus + Engine against the same database.
    restarted_nexus = Nexus(lab.config)
    restarted_engine = Engine(restarted_nexus)
    with restarted_nexus.store.read() as tx:
        assert is_paused(tx) is True
        assert (
            tx.scalar(db.meta.select().with_only_columns(db.meta.c.value).where(db.meta.c.key == "schema_version"))
            == "4"
        )

    before_work = len(lab.runs("work"))
    # Tick multiple times: verification continues, but no new work/plan/review runs start.
    deadline = time.monotonic() + 15
    while lab.objective(verify_obj["id"])["state"] != "acceptance":
        assert time.monotonic() < deadline
        restarted_engine.tick()
        time.sleep(0.02)

    assert len(lab.runs("work")) == before_work
    assert lab.runs("plan") == []
    assert lab.runs("review") == []
    assert lab.objective(plan_obj["id"])["state"] == "planning"
    assert lab.task("rev")["state"] == "reviewing"

    # Resume via API: work, planning and review resume.
    resumed_resp = api.post("/api/system/resume", json={})
    assert resumed_resp.status_code == 200 and resumed_resp.json() == {"ok": True, "paused": False}
    assert api.get("/api/state").json()["system"]["paused"] is False
    assert [e["type"] for e in lab.events("system.resumed")] == ["system.resumed"]

    # Switch pinned agent on work task to fast beta and allow parallel runs so work, plan and review all start.
    lab.nexus.update_agent("beta", max_parallel=3)
    lab.nexus.reassign_task(lab.task("one")["id"], "beta")
    deadline = time.monotonic() + 15
    while not (len(lab.runs("work")) > before_work and lab.runs("plan") and lab.runs("review")):
        assert time.monotonic() < deadline
        restarted_engine.tick()
        time.sleep(0.02)
    assert lab.objective(work_obj["id"])["state"] in ("active", "acceptance")
    # Cancel open objectives so no slow background mock processes linger after the test.
    for oid in (work_obj["id"], plan_obj["id"], review_obj["id"]):
        if lab.objective(oid)["state"] not in ("accepted", "cancelled"):
            lab.nexus.cancel_objective(oid)
    deadline = time.monotonic() + 15
    while any(r["state"] != "finished" for r in lab.rows(db.runs)):
        assert time.monotonic() < deadline
        restarted_engine.tick()
        time.sleep(0.02)


def test_finish_verify_preserves_error_when_stderr_log_is_empty(lab, user_repo):
    project = lab.nexus.add_project(user_repo)
    objective = lab.nexus.create_objective(
        project["id"],
        {"title": "Check", "tasks": [{"key": "t1", "title": "T1", "checks": [{"id": "c", "run": "true"}]}]},
    )
    task = lab.task("t1")

    def make_verify_run(stderr_content: str | None) -> str:
        run_id = new_id("run")
        with lab.store.write() as tx:
            tx.insert(
                db.runs,
                id=run_id,
                project_id=project["id"],
                objective_id=objective["id"],
                task_id=task["id"],
                kind="verify",
                purpose="task",
                seq=1,
                executor="supervised",
                state="running",
                start_commit=objective["head_commit"],
                end_commit=objective["head_commit"],
                signals={},
                usage={},
                out_offset=0,
                err_offset=0,
                event_seq=0,
                created_at=now(),
                started_at=now(),
            )
        run_dir = lab.config.runs / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        if stderr_content is not None:
            (run_dir / "stderr.log").write_text(stderr_content, encoding="utf-8")
        return run_id

    # Case 1: stderr.log exists and is empty -> must preserve outcome error, not overwrite with "".
    run_empty = make_verify_run("")
    with lab.store.read() as tx:
        row = tx.get(db.runs, run_empty)
    lab.engine._finish_verify(
        row, {"reason": "timeout", "detail": "no result within 60 s", "exit_code": None, "signal": None}
    )
    with lab.store.read() as tx:
        assert tx.get(db.runs, run_empty)["error"] == "no result within 60 s"

    # Case 2: stderr.log has only whitespace -> still preserves outcome error.
    run_ws = make_verify_run("   \n\t  ")
    with lab.store.read() as tx:
        row = tx.get(db.runs, run_ws)
    lab.engine._finish_verify(
        row, {"reason": "timeout", "detail": "no result within 30 s", "exit_code": None, "signal": None}
    )
    with lab.store.read() as tx:
        assert tx.get(db.runs, run_ws)["error"] == "no result within 30 s"

    # Case 3: stderr.log has actual text -> prefers stderr text.
    run_stderr = make_verify_run("AssertionError: boom\n")
    with lab.store.read() as tx:
        row = tx.get(db.runs, run_stderr)
    lab.engine._finish_verify(row, {"reason": "exited", "detail": "", "exit_code": 1, "signal": None})
    with lab.store.read() as tx:
        assert tx.get(db.runs, run_stderr)["error"] == "AssertionError: boom"

    # Case 4: stderr.log empty and outcome error empty -> fallback message.
    run_fallback = make_verify_run("")
    with lab.store.read() as tx:
        row = tx.get(db.runs, run_fallback)
    lab.engine._finish_verify(row, {"reason": "lost", "detail": ""})
    with lab.store.read() as tx:
        assert tx.get(db.runs, run_fallback)["error"] == "the check ended without a result"


def test_sweep_uses_single_read_transaction_and_engine_prunes_errors_and_tracks_last_tick(lab, user_repo, monkeypatch):
    lab.agent("solo", recipe="files", files={"a": {"a.txt": "1\n"}})
    project = lab.nexus.add_project(user_repo)
    objective = lab.nexus.create_objective(
        project["id"],
        {"title": "Sweep", "tasks": [{"key": "a", "title": "A", "review": False}]},
    )
    lab.until_objective(objective["id"], "acceptance")
    task = lab.task("a")

    # Create several extra finished run dirs & workspaces so N+1 would be obvious.
    extra_ids = []
    with lab.store.write() as tx:
        for idx in range(5):
            rid = new_id("run")
            extra_ids.append(rid)
            tx.insert(
                db.runs,
                id=rid,
                project_id=project["id"],
                objective_id=objective["id"],
                task_id=task["id"],
                kind="work",
                purpose="",
                seq=idx + 10,
                agent_id="solo",
                pool_id="pool-solo",
                executor="supervised",
                state="finished",
                outcome="completed",
                start_commit=objective["head_commit"],
                end_commit=objective["head_commit"],
                signals={},
                usage={},
                out_offset=0,
                err_offset=0,
                event_seq=0,
                created_at=now(),
                finished_at=now(),
            )
            (lab.config.runs / rid).mkdir(exist_ok=True)
            (lab.config.workspaces / rid).mkdir(exist_ok=True)

    reads = 0
    real_read = lab.store.read

    def counting_read():
        nonlocal reads
        reads += 1
        return real_read()

    monkeypatch.setattr(lab.store, "read", counting_read)
    lab.engine._sweep()
    assert reads == 1
    # Workspaces of finished runs for done tasks are removed.
    for rid in extra_ids:
        assert not (lab.config.workspaces / rid).exists()

    # Stale _errors cleanup and last_tick_at tracking.
    monkeypatch.setattr(lab.store, "read", real_read)
    lab.nexus.set_held("objective", objective["id"], True)
    lab.engine._errors["run_nonexistent"] = "RuntimeError: gone"
    lab.engine._errors[objective["id"]] = "RuntimeError: held objective stays"
    lab.engine.tick()
    assert lab.engine.last_tick_at is not None
    assert "run_nonexistent" not in lab.engine._errors
    assert objective["id"] in lab.engine._errors


def test_shim_deduplicates_setup_log_and_handles_stat_oserror(tmp_path, monkeypatch):
    # Setup prints 70 bytes; with max_output_bytes=100, double counting setup.log (140 > 100) would fail.
    run_id = "run_dedup_test"
    run = RunDir(tmp_path / run_id)
    env = {"PATH": __import__("os").environ["PATH"]}
    run.prepare(
        Spec(
            run_id=run_id,
            argv=[sys.executable, "-c", "print('ok')"],
            cwd=str(tmp_path),
            env=env,
            setup=[
                [
                    sys.executable,
                    "-c",
                    "import sys, time; sys.stdout.write('x' * 70); sys.stdout.flush(); time.sleep(0.25)",
                ]
            ],
            max_output_bytes=100,
        )
    )
    run.launch()
    deadline = time.monotonic() + 15
    while (result := run.result()) is None:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    assert (result["reason"], result["exit_code"]) == ("exited", 0)

    # OSError from log.stat() during _wait must not crash the supervisor before exit.json.
    sup_dir = tmp_path / "stat_oserror"
    sup_dir.mkdir()
    supervisor = Supervisor(sup_dir)
    supervisor.spec = {
        "run_id": "run_stat_err",
        "cwd": str(tmp_path),
        "env": env,
        "timeout": 30,
        "idle_timeout": 30,
        "max_output_bytes": 10000,
    }
    real_stat = Path.stat

    def flaky_stat(self: Path, *args, **kwargs):
        if self.name in ("stdout.log", "stderr.log"):
            raise OSError("simulated stat failure")
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", flaky_stat)
    out_result: dict = {}
    code = supervisor._run_one(
        [sys.executable, "-c", "import time; time.sleep(0.25)"], "stdout.log", "stderr.log", out_result
    )
    assert code == 0 and out_result["reason"] == "exited"


def test_daemon_stop_joins_all_threads_without_hanging(lab, monkeypatch):
    # Stop before start must not raise.
    idle_daemon = Daemon(lab.nexus)
    idle_daemon.stop()

    # Normal start/stop joins both engine and probe threads cleanly.
    lab.agent("solo")
    daemon = Daemon(lab.nexus)
    daemon.start()
    time.sleep(0.1)
    daemon.stop()
    assert all(not thread.is_alive() for thread in daemon._threads)

    # Hung probe must not hang daemon.stop() beyond the short probe timeout.
    entered = threading.Event()
    release = threading.Event()

    def slow_probe(_agent_id: str):
        entered.set()
        release.wait(30)
        return lab.rows(db.agents)[0]

    monkeypatch.setattr(lab.nexus, "probe_agent", slow_probe)
    daemon2 = Daemon(lab.nexus)
    # Use a tiny timeout by patching Thread.join for the probe thread check.
    orig_join = threading.Thread.join
    join_timeouts: dict[str, float | None] = {}

    def record_join(self: threading.Thread, timeout: float | None = None):
        join_timeouts[self.name] = timeout
        return orig_join(self, min(timeout, 0.2) if timeout is not None and self.name == "probe" else timeout)

    monkeypatch.setattr(threading.Thread, "join", record_join)
    daemon2.start()
    assert entered.wait(5)
    started = time.monotonic()
    daemon2.stop()
    elapsed = time.monotonic() - started
    release.set()
    assert "engine" in join_timeouts and "probe" in join_timeouts
    assert join_timeouts["probe"] is not None and join_timeouts["probe"] <= 10.0
    assert elapsed < 5.0


def test_enriched_agents_active_chats_and_diagnostics(api, lab, user_repo):
    lab.agent("worker", delay=30)
    lab.agent("chatter", delay=30)
    lab.agent("quota_agent")
    lab.agent("broken_agent")
    lab.agent("off_agent")
    lab.agent("idle_agent", recipe="files", files={"done": {"f.txt": "ok\n"}})

    with lab.store.write() as tx:
        tx.update(db.pools, "pool-quota_agent", state="exhausted", resets_at=in_seconds(3600))
        tx.update(db.agents, "broken_agent", health="unavailable", health_detail="not_signed_in: login needed")
        tx.update(db.agents, "off_agent", enabled=False)

    project1 = lab.nexus.add_project(user_repo, name="alpha-proj")
    project2 = lab.nexus.add_project(user_repo.parent / "proj2", name="beta-proj", create=True)
    lab.nexus.remember(project1["id"], "note", "Active memory 1")
    mem2 = lab.nexus.remember(project1["id"], "note", "Retired memory")
    lab.nexus.edit_memory(mem2["id"], status="retired")
    lab.nexus.remember(project2["id"], "decision", "Decision 1")
    lab.nexus.remember(project2["id"], "constraint", "Constraint 1")

    # Give idle_agent a finished run so last_run is populated.
    done_obj = lab.nexus.create_objective(
        project1["id"],
        {"title": "Done work", "tasks": [{"key": "done", "title": "Done", "agent": "idle_agent", "review": False}]},
    )
    lab.until_objective(done_obj["id"], "acceptance")

    # Give worker an active run with activity.
    work_obj = lab.nexus.create_objective(
        project1["id"],
        {"title": "Live work", "tasks": [{"key": "live", "title": "Live", "agent": "worker", "review": False}]},
    )
    live_run = lab.run_until(
        lambda: next(
            (r for r in lab.runs("work") if r["objective_id"] == work_obj["id"] and r["state"] == "running"), None
        )
    )
    with lab.store.write() as tx:
        tx.insert(
            db.run_events,
            run_id=live_run["id"],
            seq=999,
            ts=now(),
            kind="tool",
            text="Running pytest",
            data={},
        )

    # Create an active chat answer for chatter with steps.
    convo = chats.Chats(lab.nexus).start(project2["id"], "Explain architecture", agent_id="chatter")
    with lab.store.write() as tx:
        msg = tx.find(db.chat_messages, db.chat_messages.c.chat_id == convo["id"], db.chat_messages.c.role == "agent")[
            0
        ]
        tx.update(
            db.chat_messages,
            msg["id"],
            state="running",
            started_at=now(),
            steps=[{"kind": "tool", "text": "Reading README.md"}],
        )
        # Add an engine.error event for errors_count & diagnostics.recent_errors.
        tx.event("engine.error", project_id=project1["id"], objective_id=work_obj["id"], what="dispatch", error="boom")

    state = api.get("/api/state").json()
    assert state["system"]["paused"] is False
    assert state["system"]["errors_count"] == 1

    by_proj = {p["name"]: p["memory_entries"] for p in state["projects"]}
    assert by_proj == {"alpha-proj": 1, "beta-proj": 2}

    assert len(state["active_chats"]) == 1
    ac = state["active_chats"][0]
    assert ac["chat_id"] == convo["id"]
    assert ac["project_id"] == project2["id"]
    assert ac["project_name"] == "beta-proj"
    assert ac["agent_id"] == "chatter"
    assert ac["state"] == "running"
    assert ac["last_step"] == "Reading README.md"

    by_agent = {a["id"]: a for a in state["agents"]}
    assert by_agent["worker"]["runtime_state"] == "working"
    assert by_agent["worker"]["current_work"]["kind"] == "work"
    assert by_agent["worker"]["current_work"]["id"] == live_run["id"]
    assert by_agent["worker"]["current_work"]["objective_id"] == work_obj["id"]
    assert by_agent["worker"]["current_work"]["objective_title"] == "Live work"
    assert by_agent["worker"]["current_work"]["task_key"] == "live"
    assert by_agent["worker"]["current_work"]["activity"] == "Running pytest"

    assert by_agent["chatter"]["runtime_state"] == "working"
    assert by_agent["chatter"]["current_work"]["kind"] == "chat"
    assert by_agent["chatter"]["current_work"]["chat_id"] == convo["id"]
    assert by_agent["chatter"]["current_work"]["activity"] == "Reading README.md"

    assert by_agent["quota_agent"]["runtime_state"] == "waiting_quota"
    assert by_agent["broken_agent"]["runtime_state"] == "unavailable"
    assert by_agent["off_agent"]["runtime_state"] == "disabled"
    assert by_agent["idle_agent"]["runtime_state"] == "idle"
    assert by_agent["idle_agent"]["current_work"] is None
    last = by_agent["idle_agent"]["last_run"]
    assert last is not None
    assert last["kind"] == "work"
    assert last["outcome"] == "completed"
    assert last["task_key"] == "done"
    assert last["objective_title"] == "Done work"
    assert last["error"] == ""

    # When paused, idle_agent becomes "paused" while disabled/unavailable/working stay accurate.
    api.post("/api/system/pause", json={})
    paused_agents = {a["id"]: a["runtime_state"] for a in api.get("/api/state").json()["agents"]}
    assert paused_agents["idle_agent"] == "paused"
    assert paused_agents["disabled" if False else "off_agent"] == "disabled"
    assert paused_agents["broken_agent"] == "unavailable"
    assert paused_agents["worker"] == "working"
    api.post("/api/system/resume", json={})

    # Seed serve.log with secrets and normal lines, plus a stalled run, then check GET /api/diagnostics.
    token = lab.config.token()
    (lab.config.home / "serve.log").write_text(
        "\n".join(
            [
                "2026-12-31 12:00:00 nexus.engine WARNING normal diagnostic line",
                f"http://localhost:8787/#token={token}",
                f"raw token leak {token}",
                "Authorization: Bearer super-secret-jwt-value",
                "X-Orbit-Key: orbit-top-secret",
                "ANTHROPIC_API_KEY=sk-ant-api03-secretvalue123456",
                "HTTPS_PROXY=http://alice:hunter2@proxy.local:8080",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    # Create a stalled supervised run (no supervisor alive, no exit.json) and an expired external run.
    lab.nexus.add_pool("ext", "mcp", "MCP", "none")
    lab.nexus.add_agent("ext_agent", "mcp", "ext")
    stalled_sup_id = new_id("run")
    stalled_ext_id = new_id("run")
    with lab.store.write() as tx:
        tx.insert(
            db.runs,
            id=stalled_sup_id,
            project_id=project1["id"],
            objective_id=work_obj["id"],
            task_id=None,
            kind="plan",
            purpose="",
            seq=1,
            agent_id="idle_agent",
            pool_id="pool-idle_agent",
            executor="supervised",
            state="running",
            start_commit=work_obj["head_commit"],
            end_commit=work_obj["head_commit"],
            signals={},
            usage={},
            out_offset=0,
            err_offset=0,
            event_seq=0,
            created_at=in_seconds(-300),
            started_at=in_seconds(-300),
        )
        tx.insert(
            db.runs,
            id=stalled_ext_id,
            project_id=project1["id"],
            objective_id=work_obj["id"],
            task_id=None,
            kind="plan",
            purpose="",
            seq=2,
            agent_id="ext_agent",
            pool_id="ext",
            executor="external",
            state="running",
            start_commit=work_obj["head_commit"],
            end_commit=work_obj["head_commit"],
            signals={},
            usage={},
            out_offset=0,
            err_offset=0,
            event_seq=0,
            lease_until=in_seconds(-60),
            created_at=in_seconds(-300),
            started_at=in_seconds(-300),
        )

    diag = api.get("/api/diagnostics").json()
    assert set(diag) >= {
        "version",
        "running",
        "paused",
        "db",
        "disk",
        "isolation",
        "counts",
        "stalled_runs",
        "recent_errors",
        "agents",
        "log_tail",
    }
    assert diag["db"]["schema_version"] == 4
    assert diag["db"]["integrity_ok"] is True
    assert diag["db"]["integrity_detail"] == "ok"
    assert diag["disk"]["free_bytes"] > 0 and diag["disk"]["home_bytes"] >= 0
    assert diag["counts"]["projects"] == 2
    assert diag["counts"]["active_chats"] == 1
    stalled_reasons = {r["id"]: r["reason"] for r in diag["stalled_runs"]}
    assert stalled_reasons[stalled_sup_id] == "supervisor_dead"
    assert stalled_reasons[stalled_ext_id] == "lease_expired"
    assert live_run["id"] not in stalled_reasons
    assert len(diag["recent_errors"]) == 1 and diag["recent_errors"][0]["what"] == "dispatch"

    joined_log = "\n".join(diag["log_tail"])
    assert "normal diagnostic line" in joined_log
    for secret in (token, "super-secret-jwt-value", "orbit-top-secret", "sk-ant-api03-secretvalue123456", "hunter2"):
        assert secret not in joined_log

    # Clean up the slow running process.
    lab.nexus.cancel_objective(work_obj["id"])
    lab.run_until(lambda: all(r["state"] == "finished" for r in lab.runs("work")))


def test_cli_pause_resume_backup_and_doctor_json(lab, user_repo, tmp_path, monkeypatch):
    monkeypatch.setenv("NEXUS_HOME", str(lab.config.home))
    monkeypatch.setenv("NEXUS_DATABASE_URL", lab.config.database_url)
    monkeypatch.setattr(cli.console, "width", 100)
    runner = CliRunner()

    def run_cli(*args: str, code: int = 0) -> str:
        result = runner.invoke(cli.app, list(args))
        assert result.exit_code == code, result.output
        return result.output

    project = lab.nexus.add_project(user_repo, name="backup-proj")

    assert "паузу" in run_cli("pause-all")
    with lab.store.read() as tx:
        assert is_paused(tx) is True
    assert "снята" in run_cli("resume-all")
    with lab.store.read() as tx:
        assert is_paused(tx) is False

    # Backup test (SQLite vs PostgreSQL).
    backup_file = tmp_path / "backups" / "nexus-backup.db"
    if lab.store.sqlite:
        out = run_cli("backup", str(backup_file))
        assert "Резервная копия создана" in out
        assert backup_file.exists()
        assert not list(backup_file.parent.glob(".*"))
        with sqlite3.connect(backup_file) as conn:
            assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            assert conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone() == ("4",)
            names = [row[0] for row in conn.execute("SELECT name FROM projects").fetchall()]
            assert names == [project["name"]]

        # Refuses directory target and active database path.
        assert "каталог" in run_cli("backup", str(tmp_path / "backups"), code=1)
        active_db = str(lab.store.engine.url.database)
        assert "активной базой" in run_cli("backup", active_db, code=1)

        # Simulate PostgreSQL refusal.
        monkeypatch.setattr(lab.store, "sqlite", False)
        with pytest.raises(NexusError, match="SQLite"):
            lab.nexus.backup_database(tmp_path / "pg.db")
        monkeypatch.setattr(lab.store, "sqlite", True)
    else:
        assert "SQLite" in run_cli("backup", str(backup_file), code=1)

    # `nexus doctor --json` outputs valid JSON including DB integrity and stalled_runs.
    monkeypatch.setenv("NEXUS_ISOLATION", "none")
    doctor_out = run_cli("doctor", "--json")
    data = json.loads(doctor_out)
    assert data["ok"] is True
    assert data["db"]["integrity_ok"] is True
    assert data["db"]["schema_version"] == 4
    assert data["stalled_runs"] == []
    assert data["paused"] is False
    assert isinstance(data["checks"], list) and len(data["checks"]) >= 5


def test_orbit_compatibility_preserved(api, lab, user_repo):
    project = lab.nexus.add_project(user_repo, name="orbit-proj")
    lab.nexus.create_objective(project["id"], {"title": "Goal", "tasks": [{"key": "a", "title": "A"}]})
    key = api.post(f"/api/orbit/{project['id']}", json={}).json()["key"]
    assert api.get("/api/orbit").json() == {"project_id": project["id"]}
    client = TestClient(create_app(lab.nexus), base_url="http://localhost:8787")
    resp = client.get("/orbit/v1/status", headers={"Origin": "http://localhost:8000", "X-Orbit-Key": key})
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["id"] == project["id"] and payload["project"] == "orbit-proj"
    assert len(payload["goals"]) == 1 and payload["goals"][0]["title"] == "Goal"


def test_queries_diagnostics_direct(lab):
    with lab.store.read() as tx:
        diag = queries.diagnostics(tx, lab.config)
    assert diag["db"]["integrity_ok"] is True
    assert diag["db"]["schema_version"] == 4
    assert diag["paused"] is False
    assert diag["stalled_runs"] == []
