import json

import pytest
from fastapi.testclient import TestClient

from lab import Lab
from nexus import chats, db
from nexus.api.app import create_app
from nexus.engine.engine import Engine
from test_chat import PLAN, answered, offer, said


@pytest.fixture
def setup_chat(tmp_path, database_url, user_repo):
    lab = Lab(tmp_path / "home", database_url)
    project = lab.nexus.add_project(user_repo)
    lab.agent("alpha", replies=[offer(PLAN)])
    talks = chats.Chats(lab.nexus)
    chat = talks.start(project["id"], "Привет")
    return lab, project, talks, chat


def test_snapshot(setup_chat):
    lab, project, _, chat = setup_chat
    objective = lab.nexus.create_objective(project["id"], {"title": "План"})
    lab.nexus.set_paused(True)
    with lab.store.write() as tx:
        refs = dict(project_id=project["id"], objective_id=objective["id"], created_at=objective["created_at"])
        tx.insert(db.runs, id="run_test", kind="plan", seq=1, executor="supervised", state="running", **refs)
        tx.insert(
            db.approvals,
            id="approval_test",
            kind="plan",
            subject=objective["id"],
            title="План",
            detail={"private": "raw-log-secret"},
            state="pending",
            **refs,
        )
        tx.update(db.agents, "alpha", config={"env": {"API_KEY": "private-value"}})
        tx.update(db.pools, "pool-alpha", state="exhausted", resets_at="2099-01-01T00:00:00Z")
        tx.event("engine.error", what="test", error="raw-log-secret")
    with lab.store.read() as tx:
        brief = chats.brief(tx, chat, project, "0" * 40)
    assert all(secret not in brief for secret in (lab.config.token(), "private-value", "raw-log-secret"))
    state = json.loads(brief.split("## System state of NEXUS (read-only snapshot)\n")[1].splitlines()[0])
    assert state["paused"] and state["recent_engine_errors"] == 1
    assert state["projects"][0]["name"] == project["name"]
    assert state["agents"][0]["id"] == "alpha"
    assert state["pools"][0]["resets_at"].startswith("2099")
    assert state["active_chats"][0]["chat_id"] == chat["id"]
    assert state["active_runs"][0]["id"] == "run_test"
    assert state["approvals"][0]["id"] == "approval_test"
    assert state["projects"][0]["open_objectives"] == 1


@pytest.mark.parametrize("body", [None, {"title": "Цель", "description": "Задача", "autonomy": "manual"}])
def test_confirmation(setup_chat, body):
    lab, _, _, chat = setup_chat
    answer = answered(lab, chat)[-1]
    client = TestClient(
        create_app(lab.nexus, {"testserver"}), headers={"Authorization": f"Bearer {lab.config.token()}"}
    )
    url = f"/api/proposals/{answer['id']}"
    assert client.post(url, headers={"Origin": "https://foreign.example"}).status_code == 403
    assert client.post(url, content="{}").status_code == 415
    result = client.post(url, **({"json": body} if body else {}))
    assert result.status_code == 200
    for key in ("title", "description", "autonomy"):
        assert result.json()[key] == (body or answer["proposal"])[key]
    assert client.post(url).status_code == 409
    assert len(lab.rows(db.objectives)) == 1
    assert lab.rows(db.tasks)[0]["pinned_agent"] is None
    assert said(lab, chat)[-1]["proposal"] == answer["proposal"]


def test_link_failure_rolls_back_plan(setup_chat, monkeypatch):
    lab, _, talks, chat = setup_chat
    answer = answered(lab, chat)[-1]
    original = db.Tx.update

    def fail_link(self, table, *args, **kwargs):
        if table is db.chat_messages and "objective_id" in kwargs:
            raise RuntimeError("link failed")
        return original(self, table, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(db.Tx, "update", fail_link)
        with pytest.raises(RuntimeError, match="link failed"):
            talks.accept(answer["id"])
    assert not lab.rows(db.objectives) and not lab.rows(db.tasks) and not lab.rows(db.approvals)
    assert talks.accept(answer["id"])["id"] == said(lab, chat)[-1]["objective_id"]


@pytest.mark.parametrize("failure", ["provider_error", "quota_exhausted"])
def test_restart_does_not_return_to_failed_agent(setup_chat, failure):
    lab, _, _, chat = setup_chat
    lab.agent("beta")
    lab.engine.answers._finish(said(lab, chat)[-1], failure, "limit")
    second = said(lab, chat)[-1]
    assert second["agent_id"] == "beta"
    # The first pool recovered while the second agent was answering.
    with lab.store.write() as tx:
        tx.update(db.pools, "pool-alpha", state="available", resets_at=None)
        tx.update(db.agents, "beta", enabled=False)
        tx.update(db.chat_messages, second["id"], signals={"last_message": "Начало ответа"})
    restarted = Engine(lab.nexus)
    restarted.answers._finish(second, "interrupted", "")
    restarted.answers._finish(second, "interrupted", "")
    question, first, last = said(lab, chat)
    assert question["text"] == "Привет"
    assert first["outcome"] == failure
    assert (last["outcome"], last["text"]) == ("interrupted", "Начало ответа")
