"""What the user can do while agents are working."""

from __future__ import annotations

import pytest

from lab import Lab
from nexus import db, demo
from nexus.util import Conflict, NexusError


@pytest.fixture
def lab(tmp_path, database_url):
    lab = Lab(tmp_path / "home", database_url)
    lab.agent("alpha", priority=1)
    lab.agent("beta")
    return lab


@pytest.fixture
def objective(lab, user_repo):
    return lab.nexus.create_objective(lab.nexus.add_project(user_repo)["id"], demo.objective())


def working(lab: Lab) -> None:
    """Wait until the first agent has finished two items, so that there is something to keep. After that
    it does nothing until somebody stops it, so no test depends on being faster than the agent."""
    lab.nexus.update_agent("alpha", config={"behaviour": {"stop": {"after": 2, "how": "hang"}}})
    lab.run_until(lambda: len(lab.rows(db.run_events, db.run_events.c.text.like("Finished%"))) == 2)
    lab.nexus.update_agent("alpha", config={"behaviour": {}})  # its next run is an ordinary one


def test_pause_keeps_the_work_and_resume_continues(lab, objective):
    working(lab)
    lab.nexus.set_held("objective", objective["id"], True)
    lab.run_until(lambda: lab.runs()[0]["state"] == "finished")
    [run] = lab.runs()
    assert run["outcome"] == "paused" and run["end_commit"] != run["start_commit"]
    for _ in range(20):
        lab.engine.tick()
    assert len(lab.runs()) == 1

    lab.nexus.set_held("objective", objective["id"], False)
    lab.until_objective(objective["id"], "acceptance")
    second = lab.rows(db.handoffs)[1]["packet"]
    passed = [c["id"] for c in second["criteria"] if c["status"] == "passed"]
    assert passed == ["add", "list"]


def test_reassign_hands_over_to_the_chosen_agent(lab, objective):
    working(lab)
    lab.nexus.reassign_task(lab.task("todo")["id"], "beta")
    lab.until_objective(objective["id"], "acceptance")
    assert [(r["agent_id"], r["outcome"]) for r in lab.runs()] == [("alpha", "reassigned"), ("beta", "completed")]
    assert lab.rows(db.handoffs)[1]["reason"] == "reassigned"


def test_cancel_stops_the_process_and_publishes_nothing(lab, objective):
    working(lab)
    lab.nexus.cancel_objective(objective["id"])
    lab.run_until(lambda: lab.runs()[0]["state"] == "finished")
    assert lab.runs()[0]["outcome"] == "cancelled"
    assert lab.task("todo")["state"] == "cancelled"
    assert lab.objective(objective["id"])["published_branch"] is None
    lab.engine._swept = 0
    lab.engine.tick()
    assert list(lab.config.workspaces.iterdir()) == []


def test_a_drill_hands_over_like_a_real_limit(lab, objective):
    working(lab)
    lab.nexus.simulate_quota(lab.runs()[0]["id"])
    lab.until_objective(objective["id"], "acceptance")
    assert [r["outcome"] for r in lab.runs()] == ["quota_exhausted", "completed"]
    with lab.store.read() as tx:
        assert tx.get(db.pools, "pool-alpha")["reset_source"] == "simulated"


def test_declined_result_comes_back_with_the_wish(lab, objective):
    approval = lab.run_until(lambda: lab.approval("accept"))
    with pytest.raises(NexusError, match="what should change"):
        lab.nexus.decide(approval["id"], False)
    lab.nexus.decide(approval["id"], False, "Please support priorities")
    follow_up = lab.task("change-1")
    assert follow_up["description"] == "Please support priorities"
    assert lab.objective(objective["id"])["state"] == "active"
    with pytest.raises(Conflict):
        lab.nexus.decide(approval["id"], True)


def test_strict_autonomy_asks_for_the_plan_first(lab, user_repo):
    spec = demo.objective()
    spec.autonomy = "manual"
    objective = lab.nexus.create_objective(lab.nexus.add_project(user_repo)["id"], spec)
    for _ in range(10):
        lab.engine.tick()
    assert (objective["state"], lab.runs()) == ("plan_review", [])
    task = lab.task("todo")
    lab.nexus.update_draft(task["id"], {"title": "Better title"})
    with pytest.raises(NexusError, match="unknown check"):
        lab.nexus.update_draft(task["id"], {"checks": []})
    lab.nexus.decide(lab.approval("plan")["id"], True)
    with pytest.raises(Conflict):
        lab.nexus.update_draft(task["id"], {"title": "Too late"})
    assert lab.task("todo")["title"] == "Better title"
    review = lab.run_until(lambda: lab.approval("review"))
    assert review["detail"] == {"why": "autonomy"}


def test_an_agent_can_write_the_plan(lab, user_repo):
    plan = {"tasks": [t.model_dump(exclude={"agent"}) for t in demo.objective().tasks or []]}
    lab.agent("planner", capabilities=["plan"], priority=5, plan=plan)
    spec = demo.objective().model_dump(exclude={"tasks"})
    objective = lab.nexus.create_objective(lab.nexus.add_project(user_repo)["id"], spec)
    approval = lab.run_until(lambda: lab.approval("plan"))
    assert approval["detail"] == {"tasks": 1, "planned_by": "planner"}
    assert lab.objective(objective["id"])["state"] == "plan_review"
    lab.nexus.decide(approval["id"], True)
    lab.until_objective(objective["id"], "acceptance")


def test_after_a_failed_plan_somebody_else_plans(lab, user_repo):
    plan = {"tasks": [t.model_dump(exclude={"agent"}) for t in demo.objective().tasks or []]}
    lab.agent("rambler", capabilities=["plan"], priority=5, plan={"tasks": []})
    lab.agent("planner", capabilities=["plan"], priority=4, plan=plan)
    spec = demo.objective().model_dump(exclude={"tasks"})
    lab.nexus.create_objective(lab.nexus.add_project(user_repo)["id"], spec)
    lab.run_until(lambda: lab.approval("plan"))
    assert [(r["agent_id"], r["outcome"]) for r in lab.runs("plan")] == [
        ("rambler", "failed"), ("planner", "completed")
    ]  # fmt: skip


def test_the_user_can_help_a_blocked_task(tmp_path, database_url, user_repo):
    lab = Lab(tmp_path / "home", database_url)
    lab.agent("liar", lie=True)
    lab.nexus.create_objective(lab.nexus.add_project(user_repo)["id"], demo.objective())
    approval = lab.run_until(lambda: lab.approval("blocked"))
    lab.nexus.update_agent("liar", enabled=False)
    lab.agent("honest")
    lab.nexus.decide(approval["id"], True, "Really write the code this time")
    lab.run_until(lambda: lab.approval("accept"))
    assert lab.rows(db.handoffs)[-1]["packet"]["human_note"] == "Really write the code this time"


def test_the_user_can_correct_the_shared_memory(lab, objective):
    working(lab)
    lab.nexus.set_held("objective", objective["id"], True)
    lab.run_until(lambda: lab.runs()[0]["state"] == "finished")
    wrong, outdated = lab.rows(db.memory)
    lab.nexus.edit_memory(wrong["id"], text="Ids are random")
    lab.nexus.edit_memory(outdated["id"], status="retired")
    lab.nexus.remember(objective["project_id"], "constraint", "No dependencies")
    lab.nexus.set_held("objective", objective["id"], False)
    lab.run_until(lambda: len(lab.rows(db.handoffs)) == 2)
    memory = lab.rows(db.handoffs)[1]["packet"]["memory"]
    assert [(m["text"], m["author"]) for m in memory] == [("Ids are random", "human"), ("No dependencies", "human")]
