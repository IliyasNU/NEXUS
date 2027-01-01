"""ORBIT compatibility, schema v4 backward compatibility, and online backup/restore tests."""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from typer.testing import CliRunner

from lab import Lab
from nexus import chats, cli, config, db, queries
from nexus.api.app import create_app
from nexus.service import Nexus, is_paused

ORBIT_ORIGIN = "http://localhost:8000"
ORBIT_STATUS = "/orbit/v1/status"

EXPECTED_SCHEMA_V4_TABLES = {
    "meta",
    "projects",
    "pools",
    "agents",
    "objectives",
    "tasks",
    "task_deps",
    "runs",
    "run_events",
    "checkpoints",
    "handoffs",
    "verifications",
    "reviews",
    "memory",
    "approvals",
    "chats",
    "chat_messages",
    "events",
}


def _proposal_reply(title: str, description: str, task_key: str = "step") -> str:
    plan = {
        "title": title,
        "description": description,
        "tasks": [
            {
                "key": task_key,
                "title": f"Task {task_key}",
                "description": f"Implement {task_key}",
                "review": False,
                "criteria": [{"id": "ok", "text": "Output file exists", "check": "ok"}],
                "checks": [{"id": "ok", "run": f"test -s {task_key}.txt"}],
            }
        ],
    }
    return f"Предлагаю такой план.\n\n{chats.MARK}\n{json.dumps(plan, ensure_ascii=False)}\n```"


def _wait_chat_done(lab: Lab, chat_id: str, expected_messages: int = 2) -> list[dict]:
    def ready() -> list[dict] | None:
        with lab.store.read() as tx:
            msgs = chats.shown(tx, chat_id)["messages"]
        if len(msgs) >= expected_messages and all(m["state"] == "finished" for m in msgs):
            return msgs
        return None

    return lab.run_until(ready)


@pytest.fixture
def lab(tmp_path: Path, database_url: str) -> Lab:
    created = Lab(tmp_path / "home", database_url)
    yield created
    created.store.close()


@pytest.fixture
def api(lab: Lab) -> TestClient:
    client = TestClient(create_app(lab.nexus), base_url="http://localhost:8787")
    client.headers["Authorization"] = f"Bearer {lab.config.token()}"
    return client


def test_schema_version_4_compatible_with_1_1_0(lab: Lab) -> None:
    """Database schema stays at version 4 so a rollback to 1.1.0 works without migration."""
    assert db.SCHEMA_VERSION == 4
    assert set(db.metadata.tables) == EXPECTED_SCHEMA_V4_TABLES

    with lab.store.read() as tx:
        assert tx.scalar(select(db.meta.c.value).where(db.meta.c.key == "schema_version")) == "4"
        assert is_paused(tx) is False

    # Global pause uses the existing `meta` table and leaves schema version unchanged.
    assert lab.nexus.set_paused(True) is True
    with lab.store.read() as tx:
        assert tx.scalar(select(db.meta.c.value).where(db.meta.c.key == "system_paused")) == "1"
        assert tx.scalar(select(db.meta.c.value).where(db.meta.c.key == "schema_version")) == "4"
        assert is_paused(tx) is True

    assert lab.nexus.set_paused(False) is False
    with lab.store.read() as tx:
        assert tx.scalar(select(db.meta.c.value).where(db.meta.c.key == "system_paused")) == "0"
        assert tx.scalar(select(db.meta.c.value).where(db.meta.c.key == "schema_version")) == "4"
        assert is_paused(tx) is False


def test_orbit_contract_with_pause_active_chats_and_diagnostics(api: TestClient, lab: Lab, user_repo: Path) -> None:
    """ORBIT read-only contract stays intact with global pause, active chats, and diagnostics."""
    lab.agent(
        "fast",
        recipe="files",
        files={"done_t": {"done.txt": "ok\n"}, "ship": {"ship.txt": "ready\n"}},
        replies=[_proposal_reply("Чат-цель", "SECRET_CHAT_PROPOSAL_DESC")],
        capabilities=["work", "plan", "review"],
    )
    lab.agent("slow", delay=30, capabilities=["work", "plan"])

    one = lab.nexus.add_project(user_repo, name="orbit-main")
    two = lab.nexus.add_project(user_repo.parent / "orbit-other", name="orbit-other", create=True)

    # Objective 1 (accepted & published to branch).
    accepted_obj = lab.nexus.create_objective(
        one["id"],
        {
            "title": "Published Goal",
            "description": "SECRET_DESC_PUBLISHED",
            "tasks": [
                {
                    "key": "ship",
                    "title": "Ship",
                    "description": "SECRET_TASK_DESC_SHIP",
                    "agent": "fast",
                    "review": False,
                    "criteria": [{"id": "s", "text": "ship.txt exists", "check": "s"}],
                    "checks": [{"id": "s", "run": "test -s ship.txt"}],
                }
            ],
        },
    )
    lab.until_objective(accepted_obj["id"], "acceptance")
    accept_approval = lab.approval("accept")
    assert accept_approval is not None
    lab.nexus.decide(accept_approval["id"], approve=True)
    lab.until_objective(accepted_obj["id"], "accepted")

    # Objective 2 (one task done, second task actively running on `slow`).
    active_obj = lab.nexus.create_objective(
        one["id"],
        {
            "title": "Active Goal",
            "description": "SECRET_DESC_ACTIVE",
            "tasks": [
                {
                    "key": "done_t",
                    "title": "Done part",
                    "description": "SECRET_TASK_DONE",
                    "agent": "fast",
                    "review": False,
                    "criteria": [{"id": "d", "text": "done.txt exists", "check": "d"}],
                    "checks": [{"id": "d", "run": "test -s done.txt"}],
                },
                {
                    "key": "live_t",
                    "title": "Live part",
                    "description": "SECRET_TASK_LIVE",
                    "depends_on": ["done_t"],
                    "agent": "slow",
                    "review": False,
                },
            ],
        },
    )
    lab.run_until(
        lambda: any(
            r["objective_id"] == active_obj["id"] and r["agent_id"] == "slow" and r["state"] == "running"
            for r in lab.runs("work")
        )
    )

    # Objective 3 (held in project `one`).
    held_obj = lab.nexus.create_objective(
        one["id"],
        {
            "title": "Held Goal",
            "description": "SECRET_DESC_HELD",
            "tasks": [{"key": "h", "title": "Held task", "review": False}],
        },
    )
    lab.nexus.set_held("objective", held_obj["id"], True)

    # Objective in project `two` (must never appear when scoped to `one`).
    lab.nexus.create_objective(
        two["id"],
        {
            "title": "Other Project Goal",
            "description": "SECRET_DESC_OTHER_PROJECT",
            "tasks": [{"key": "o", "title": "Other task", "review": False}],
        },
    )

    # Start an active chat (finished + a second running/pending chat) and populate diagnostics & serve.log.
    talks = chats.Chats(lab.nexus)
    chat_done = talks.start(one["id"], "SECRET_CHAT_MESSAGE_ONE", agent_id="fast")
    _wait_chat_done(lab, chat_done["id"])
    talks.start(one["id"], "SECRET_CHAT_MESSAGE_ACTIVE", agent_id="slow")
    lab.run_until(
        lambda: any(
            m["role"] == "agent" and m["agent_id"] == "slow" and m["state"] == "running"
            for m in lab.rows(db.chat_messages)
        )
    )

    token = lab.config.token()
    (lab.config.home / "serve.log").write_text(
        f"2026-12-31 12:00:00 nexus WARNING SECRET_LOG_LINE path={user_repo} token={token}\n",
        encoding="utf-8",
    )
    with lab.store.write() as tx:
        tx.event("engine.error", what="tick", error="SECRET_DIAGNOSTIC_ERROR")

    diag = api.get("/api/diagnostics").json()
    assert diag["db"]["schema_version"] == 4
    assert diag["db"]["integrity_ok"] is True
    assert diag["counts"]["active_chats"] >= 1
    assert len(diag["recent_errors"]) >= 1

    # Unauthenticated access to admin ORBIT endpoints is refused.
    public = TestClient(create_app(lab.nexus), base_url="http://localhost:8787")
    assert public.get("/api/orbit").status_code == 401
    assert public.post(f"/api/orbit/{one['id']}", json={}).status_code == 401
    assert public.request("DELETE", "/api/orbit", json={}).status_code == 401

    assert api.get("/api/orbit").json() == {"project_id": None}
    # Admin pairing refuses cross-origin POSTs even from ORBIT's origin.
    assert api.post(f"/api/orbit/{one['id']}", json={}, headers={"Origin": ORBIT_ORIGIN}).status_code == 403
    assert api.post(f"/api/orbit/{one['id']}", json={}, headers={"Origin": "http://evil.example"}).status_code == 403

    # Connect ORBIT to project `one`.
    key = api.post(f"/api/orbit/{one['id']}", json={}).json()["key"]
    assert key and key not in (lab.config.home / "orbit.access").read_text(encoding="utf-8")
    assert api.get("/api/orbit").json() == {"project_id": one["id"]}

    # OPTIONS preflight checks.
    preflight = public.options(
        ORBIT_STATUS,
        headers={"Origin": ORBIT_ORIGIN, "Access-Control-Request-Method": "GET"},
    )
    assert preflight.status_code == 204
    assert preflight.headers["access-control-allow-origin"] == ORBIT_ORIGIN
    assert preflight.headers["access-control-allow-methods"] == "GET"
    assert preflight.headers["access-control-allow-headers"] == "X-Orbit-Key"
    assert preflight.headers["cache-control"] == "no-store"
    assert preflight.headers["vary"] == "Origin"

    for bad_headers in (
        {"Origin": "http://localhost:8001", "Access-Control-Request-Method": "GET"},
        {"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"},
        {"Access-Control-Request-Method": "GET"},
        {"Origin": ORBIT_ORIGIN, "Access-Control-Request-Method": "POST"},
        {"Origin": ORBIT_ORIGIN, "Access-Control-Request-Method": "DELETE"},
    ):
        assert public.options(ORBIT_STATUS, headers=bad_headers).status_code == 403, bad_headers

    # GET /orbit/v1/status refusals for wrong origins and wrong/missing keys.
    for bad_headers in (
        {},
        {"Origin": "http://localhost:8001", "X-Orbit-Key": key},
        {"Origin": "http://localhost:8787", "X-Orbit-Key": key},
        {"Origin": "https://evil.example", "X-Orbit-Key": key},
        {"Origin": ORBIT_ORIGIN},
        {"Origin": ORBIT_ORIGIN, "X-Orbit-Key": "wrong-key"},
        {"Origin": ORBIT_ORIGIN, "X-Orbit-Key": token},
    ):
        assert public.get(ORBIT_STATUS, headers=bad_headers).status_code == 403, bad_headers

    # ORBIT key cannot access NEXUS admin API endpoints.
    orbit_headers = {"Origin": ORBIT_ORIGIN, "X-Orbit-Key": key}
    for admin_path in ("/api/state", "/api/diagnostics", "/api/chats"):
        assert public.get(admin_path, headers=orbit_headers).status_code == 401
    assert public.post("/api/system/pause", json={}, headers=orbit_headers).status_code == 403
    assert public.post("/api/system/pause", json={}, headers={"X-Orbit-Key": key}).status_code == 401

    # Valid GET /orbit/v1/status before pause.
    resp = public.get(ORBIT_STATUS, headers=orbit_headers)
    assert resp.status_code == 200
    assert resp.headers["access-control-allow-origin"] == ORBIT_ORIGIN
    assert resp.headers["cache-control"] == "no-store"
    assert resp.headers["vary"] == "Origin"
    body = resp.json()
    assert set(body) == {"project", "id", "goals"}
    assert body["project"] == "orbit-main"
    assert body["id"] == one["id"]
    goals_by_id = {g["id"]: g for g in body["goals"]}
    assert set(goals_by_id) == {accepted_obj["id"], active_obj["id"], held_obj["id"]}
    for goal in body["goals"]:
        assert set(goal) == {"id", "title", "state", "held", "branch", "done", "total", "agents"}

    assert goals_by_id[active_obj["id"]]["done"] == 1
    assert goals_by_id[active_obj["id"]]["total"] == 2
    assert goals_by_id[active_obj["id"]]["agents"] == ["slow"]
    assert goals_by_id[held_obj["id"]]["held"] is True
    assert goals_by_id[accepted_obj["id"]]["state"] == "accepted"
    assert goals_by_id[accepted_obj["id"]]["branch"] and goals_by_id[accepted_obj["id"]]["branch"].startswith("nexus/")

    # Ensure zero leakage of descriptions, logs, chat content, diagnostics, tokens, or filesystem paths.
    forbidden_substrings = (
        "SECRET_DESC_PUBLISHED",
        "SECRET_DESC_ACTIVE",
        "SECRET_DESC_HELD",
        "SECRET_DESC_OTHER_PROJECT",
        "SECRET_TASK_DESC_SHIP",
        "SECRET_TASK_DONE",
        "SECRET_TASK_LIVE",
        "SECRET_CHAT_MESSAGE_ONE",
        "SECRET_CHAT_MESSAGE_ACTIVE",
        "SECRET_CHAT_PROPOSAL_DESC",
        "SECRET_LOG_LINE",
        "SECRET_DIAGNOSTIC_ERROR",
        "Other Project Goal",
        token,
        str(user_repo),
        str(lab.config.home),
    )
    for forbidden in forbidden_substrings:
        assert forbidden not in resp.text, f"Leaked {forbidden!r} into ORBIT status response"

    # Enable global pause and verify ORBIT status remains available and accurate without leaks.
    assert api.post("/api/system/pause", json={}).json() == {"ok": True, "paused": True}
    lab.run_until(
        lambda: all(r["state"] == "finished" for r in lab.runs("work") if r["objective_id"] == active_obj["id"])
    )
    assert api.get("/api/state").json()["system"]["paused"] is True
    assert api.get("/api/diagnostics").json()["paused"] is True

    assert (
        public.options(
            ORBIT_STATUS, headers={"Origin": ORBIT_ORIGIN, "Access-Control-Request-Method": "GET"}
        ).status_code
        == 204
    )
    paused_resp = public.get(ORBIT_STATUS, headers=orbit_headers)
    assert paused_resp.status_code == 200
    paused_goals = {g["id"]: g for g in paused_resp.json()["goals"]}
    assert paused_goals[active_obj["id"]]["done"] == 1
    assert paused_goals[active_obj["id"]]["total"] == 2
    assert paused_goals[active_obj["id"]]["agents"] == []
    for forbidden in forbidden_substrings:
        assert forbidden not in paused_resp.text

    # Re-pairing to another project immediately invalidates the old key.
    rotated_key = api.post(f"/api/orbit/{two['id']}", json={}).json()["key"]
    assert public.get(ORBIT_STATUS, headers=orbit_headers).status_code == 403
    rotated_resp = public.get(ORBIT_STATUS, headers={"Origin": ORBIT_ORIGIN, "X-Orbit-Key": rotated_key})
    assert rotated_resp.status_code == 200
    assert rotated_resp.json()["id"] == two["id"]
    assert [g["title"] for g in rotated_resp.json()["goals"]] == ["Other Project Goal"]

    # Revoking access removes orbit.access and rejects further requests.
    assert api.request("DELETE", "/api/orbit", json={}).json() == {"ok": True}
    assert api.get("/api/orbit").json() == {"project_id": None}
    assert not (lab.config.home / "orbit.access").exists()
    assert public.get(ORBIT_STATUS, headers={"Origin": ORBIT_ORIGIN, "X-Orbit-Key": rotated_key}).status_code == 403

    # Clean up running slow chat and resume pause.
    for chat in lab.rows(db.chats):
        talks.stop(chat["id"])
    lab.run_until(lambda: all(m["state"] == "finished" for m in lab.rows(db.chat_messages)))
    assert api.post("/api/system/resume", json={}).json() == {"ok": True, "paused": False}


def test_online_backup_and_restore_preserves_objectives_progress_chats_and_proposals(
    tmp_path: Path, user_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`nexus backup` produces a consistent SQLite snapshot that restores all user data intact."""
    src_home = tmp_path / "src_home"
    src_db = src_home / "nexus.db"
    src_url = f"sqlite:///{src_db}"
    src_lab = Lab(src_home, src_url)
    restored: Nexus | None = None
    try:
        (src_home / "nexus.toml").write_text('port = 8787\nisolation = "none"\n', encoding="utf-8")
        src_lab.agent(
            "alpha",
            recipe="files",
            files={"first": {"first.txt": "done\n"}},
            replies=[_proposal_reply("Предложенная цель (ожидает)", "Описание ожидающей цели", "pending")],
            capabilities=["work", "plan", "review"],
        )
        src_lab.agent(
            "beta",
            replies=[_proposal_reply("Подтверждённая цель из чата", "Описание принятой цели", "accepted")],
            capabilities=["work", "plan", "review"],
        )

        project = src_lab.nexus.add_project(user_repo, name="preserved-project")
        src_lab.nexus.remember(project["id"], "decision", "Keep SQLite schema v4 for rollback")

        # Objective 1: task `first` finishes cleanly, task `second` is held so partial progress is preserved.
        obj1 = src_lab.nexus.create_objective(
            project["id"],
            {
                "title": "Partial Progress Objective",
                "description": "Verify checkpoints, criteria, and tasks survive backup",
                "tasks": [
                    {
                        "key": "first",
                        "title": "First task",
                        "agent": "alpha",
                        "review": False,
                        "criteria": [{"id": "c1", "text": "first.txt exists", "check": "c1"}],
                        "checks": [{"id": "c1", "run": "test -s first.txt"}],
                    },
                    {
                        "key": "second",
                        "title": "Second task",
                        "depends_on": ["first"],
                        "agent": "alpha",
                        "review": False,
                    },
                ],
            },
        )
        second_task_id = src_lab.task("second")["id"]
        src_lab.nexus.set_held("task", second_task_id, True)
        src_lab.run_until(lambda: src_lab.task("first")["state"] == "done")

        # Chat 1: unanswered proposal preserved (not yet accepted).
        talks = chats.Chats(src_lab.nexus)
        chat_pending = talks.start(project["id"], "Предложи задачу для резервной копии", agent_id="alpha")
        pending_msgs = _wait_chat_done(src_lab, chat_pending["id"])
        pending_answer = pending_msgs[-1]
        assert pending_answer["proposal"] is not None
        assert pending_answer["objective_id"] is None

        # Chat 2: proposal accepted and linked to Objective 2.
        chat_accepted = talks.start(project["id"], "Сделай вторую цель", agent_id="beta")
        accepted_msgs = _wait_chat_done(src_lab, chat_accepted["id"])
        accepted_answer = accepted_msgs[-1]
        obj2 = talks.accept(accepted_answer["id"])

        # Connect ORBIT and enable global pause before taking the online backup.
        src_token = src_lab.config.token()
        orbit_key = src_lab.nexus.connect_orbit(project["id"])
        src_lab.nexus.set_paused(True)

        # Snapshot counts before backup.
        with src_lab.store.read() as tx:
            before_obj1 = queries.objective(tx, obj1["id"])
            before_chat_pending = chats.shown(tx, chat_pending["id"])
            before_chat_accepted = chats.shown(tx, chat_accepted["id"])
            before_checkpoints = len(tx.find(db.checkpoints))
            before_handoffs = len(tx.find(db.handoffs))
            before_runs = len(tx.find(db.runs))
            before_events = len(tx.find(db.events))
            before_memory = tx.find(db.memory, db.memory.c.project_id == project["id"])
        assert before_checkpoints >= 1 and before_handoffs >= 1 and before_runs >= 1

        # Create online backup via CLI `nexus backup`.
        backup_file = tmp_path / "backups" / "nexus-upgrade-backup.db"
        monkeypatch.setenv("NEXUS_HOME", str(src_home))
        monkeypatch.setenv("NEXUS_DATABASE_URL", src_url)
        runner = CliRunner()
        result = runner.invoke(cli.app, ["backup", str(backup_file)])
        assert result.exit_code == 0, result.output
        assert "Резервная копия создана" in result.output
        assert backup_file.exists()
        # Later writes to the source must not change the snapshot or the restored event history.
        assert src_lab.nexus.set_paused(False) is False

        with sqlite3.connect(backup_file) as conn:
            assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            assert conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone() == ("4",)
            assert conn.execute("SELECT value FROM meta WHERE key = 'system_paused'").fetchone() == ("1",)

        # Restore into a completely separate home directory (simulating rollback/restore).
        dst_home = tmp_path / "restored_home"
        dst_home.mkdir()
        shutil.copy2(backup_file, dst_home / "nexus.db")
        shutil.copy2(src_home / "nexus.toml", dst_home / "nexus.toml")
        shutil.copy2(src_home / "orbit.access", dst_home / "orbit.access")
        shutil.copy2(src_home / "token", dst_home / "token")
        shutil.copytree(src_home / "hubs", dst_home / "hubs")

        restored_cfg = config.load(dst_home, database_url=f"sqlite:///{dst_home / 'nexus.db'}")
        assert restored_cfg.token() == src_token
        restored = Nexus(restored_cfg)

        with restored.store.read() as tx:
            assert is_paused(tx) is True
            diag = queries.diagnostics(tx, restored_cfg)
            assert diag["db"]["schema_version"] == 4
            assert diag["db"]["integrity_ok"] is True

            after_obj1 = queries.objective(tx, obj1["id"])
            assert after_obj1["title"] == before_obj1["title"]
            assert after_obj1["state"] == before_obj1["state"]
            after_tasks = {t["key"]: t for t in after_obj1["tasks"]}
            assert after_tasks["first"]["state"] == "done"
            assert after_tasks["first"]["criteria"][0]["status"] == "passed"
            assert after_tasks["second"]["state"] == "pending"
            assert after_tasks["second"]["held"] is True

            after_obj2 = queries.objective(tx, obj2["id"])
            assert after_obj2["title"] == "Подтверждённая цель из чата"

            assert len(tx.find(db.checkpoints)) == before_checkpoints
            assert len(tx.find(db.handoffs)) == before_handoffs
            assert len(tx.find(db.runs)) == before_runs
            assert len(tx.find(db.events)) == before_events
            after_memory = tx.find(db.memory, db.memory.c.project_id == project["id"])
            assert [m["text"] for m in after_memory] == [m["text"] for m in before_memory]

            after_chat_pending = chats.shown(tx, chat_pending["id"])
            assert [m["text"] for m in after_chat_pending["messages"]] == [
                m["text"] for m in before_chat_pending["messages"]
            ]
            assert after_chat_pending["messages"][-1]["proposal"] == pending_answer["proposal"]
            assert after_chat_pending["messages"][-1]["objective_id"] is None

            after_chat_accepted = chats.shown(tx, chat_accepted["id"])
            assert [m["text"] for m in after_chat_accepted["messages"]] == [
                m["text"] for m in before_chat_accepted["messages"]
            ]
            assert after_chat_accepted["messages"][-1]["proposal"] == accepted_answer["proposal"]
            assert after_chat_accepted["messages"][-1]["objective_id"] == obj2["id"]

        # Verify restored HTTP API, proposal confirmation, and ORBIT access all work end-to-end.
        restored_api = TestClient(create_app(restored), base_url="http://localhost:8787")
        restored_api.headers["Authorization"] = f"Bearer {restored_cfg.token()}"
        assert restored_api.get("/api/state").json()["system"]["paused"] is True
        assert restored_api.get("/api/orbit").json() == {"project_id": project["id"]}

        # Replaying a confirmation after recovery must not duplicate the original objective.
        assert restored_api.post(f"/api/proposals/{accepted_answer['id']}", json={}).status_code == 409

        # Restored unaccepted proposal can still be confirmed into a new objective.
        created = restored_api.post(f"/api/proposals/{pending_answer['id']}", json={})
        assert created.status_code == 200
        assert created.json()["title"] == "Предложенная цель (ожидает)"

        # Restored ORBIT pairing works immediately with the original key.
        orbit_client = TestClient(create_app(restored), base_url="http://localhost:8787")
        orbit_resp = orbit_client.get(
            ORBIT_STATUS,
            headers={"Origin": ORBIT_ORIGIN, "X-Orbit-Key": orbit_key},
        )
        assert orbit_resp.status_code == 200
        orbit_data = orbit_resp.json()
        assert orbit_data["id"] == project["id"]
        assert orbit_data["project"] == "preserved-project"
        goal_titles = {g["title"] for g in orbit_data["goals"]}
        assert len(orbit_data["goals"]) == 3
        assert {g["id"] for g in orbit_data["goals"]} == {obj1["id"], obj2["id"], created.json()["id"]}
        assert {
            "Partial Progress Objective",
            "Подтверждённая цель из чата",
            "Предложенная цель (ожидает)",
        } <= goal_titles
    finally:
        if restored is not None:
            restored.store.close()
        src_lab.store.close()
