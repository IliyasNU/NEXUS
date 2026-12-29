"""What the user can do while agents are working."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from conftest import run_git
from lab import Lab
from nexus import db, demo, queries
from nexus.engine.states import TASK_FINAL
from nexus.service import record_quota
from nexus.util import Conflict, NexusError, in_seconds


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


def test_the_output_of_old_runs_is_deleted_and_their_history_kept(lab, objective):
    lab.until_objective(objective["id"], "acceptance")
    old, new = (lab.config.runs / r["id"] for r in (lab.runs()[0], lab.runs("verify")[0]))
    long_ago = time.time() - 91 * 86400
    os.utime(old, (long_ago, long_ago))
    lab.engine._swept = 0
    lab.engine.tick()
    assert not old.exists() and new.exists()
    with lab.store.read() as tx:
        assert queries.run_events(tx, old.name) and "add" in queries.run(tx, old.name)["summary"]


def test_an_unfinished_task_keeps_one_workspace(lab, objective):
    """Each is a copy of the whole repository, and a hard task can need a dozen attempts."""
    working(lab)
    lab.nexus.simulate_quota(lab.runs()[0]["id"])
    lab.run_until(lambda: [r["state"] for r in lab.runs()] == ["finished", "running"])
    lab.nexus.set_held("objective", objective["id"], True)
    lab.run_until(lambda: lab.runs()[1]["state"] == "finished" and not lab.engine._jobs)
    assert lab.task("todo")["state"] not in TASK_FINAL
    lab.engine._sweep()
    assert [p.name for p in lab.config.workspaces.iterdir()] == [lab.runs()[1]["id"]]


def test_remains_of_what_is_gone_are_removed(lab, objective):
    """The power can fail while a project is added or removed. What is new may still get its row."""
    lab.until_objective(objective["id"], "acceptance")
    folders = (lab.config.hubs, lab.config.assets, lab.config.runs)
    before = [sorted(folder.iterdir()) for folder in folders]
    for folder in folders:
        for name, age in (("old", 7200), ("new", 60)):
            (folder / name / "refs").mkdir(parents=True)
            os.utime(folder / name, (time.time() - age,) * 2)
        (folder / "vanished").symlink_to("/nowhere")  # like something that has gone since it was listed
    lab.engine._sweep()
    for folder, those in zip(folders, before, strict=True):
        assert sorted(folder.iterdir()) == sorted([*those, folder / "new", folder / "vanished"])


def test_a_drill_hands_over_like_a_real_limit(lab, objective):
    working(lab)
    lab.nexus.simulate_quota(lab.runs()[0]["id"])
    lab.until_objective(objective["id"], "acceptance")
    assert [r["outcome"] for r in lab.runs()] == ["quota_exhausted", "completed"]
    with lab.store.read() as tx:
        assert tx.get(db.pools, "pool-alpha")["reset_source"] == "simulated"
        texts = [e["text"] for e in queries.events(tx, limit=1000)]
        small = {e["type"] for e in queries.events(tx, limit=1000)} - {e["type"] for e in queries.events(tx, main=True)}
    assert "Окончено: работа, alpha — исчерпан лимит: учебный обрыв, лимит не израсходован" in texts
    assert {"checkpoint.created", "task.state"} <= small and "handoff.created" not in small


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


def planned(lab: Lab, user_repo, **options) -> dict:
    """An objective without a plan, which only the agent `planner` can break down."""
    for name in ("alpha", "beta"):
        lab.nexus.update_agent(name, capabilities=["work"])
    if options:
        lab.agent("planner", capabilities=["plan"], **options)
    spec = demo.objective().model_dump(exclude={"tasks"})
    return lab.nexus.create_objective(lab.nexus.add_project(user_repo)["id"], spec)


def test_the_hint_after_a_failed_planning_reaches_the_planner(lab, user_repo):
    objective = planned(lab, user_repo, plan={"tasks": []})
    lab.run_until(lambda: lab.approval("blocked"))
    assert len(lab.runs("plan")) == 3
    lab.nexus.update_agent("planner", config={"behaviour": {"stop": {"after": 0, "how": "hang"}, "delay": 60}})
    lab.nexus.decide(lab.approval("blocked")["id"], True, "One task is enough")
    run = lab.run_until(lambda: [r for r in lab.runs("plan") if r["state"] == "running"])[0]
    assert "## From the user\nOne task is enough" in (Path(run["workspace"]) / ".nexus" / "BRIEF.md").read_text()
    lab.nexus.cancel_objective(objective["id"])
    lab.run_until(lambda: lab.runs("plan")[-1]["state"] == "finished")


def test_a_declined_plan_is_written_again_with_the_comment(lab, user_repo):
    plan = {"tasks": [t.model_dump(exclude={"agent"}) for t in demo.objective().tasks or []]}
    objective = planned(lab, user_repo, plan=plan, delay=0.5)
    lab.run_until(lambda: lab.approval("plan"))
    lab.nexus.decide(lab.approval("plan")["id"], False, "Split off the storage")
    assert lab.objective(objective["id"])["state"] == "planning" and lab.rows(db.tasks) == []
    [run] = lab.run_until(lambda: [r for r in lab.runs("plan") if r["state"] == "running"])
    brief = (Path(run["workspace"]) / ".nexus" / "BRIEF.md").read_text()
    assert "## From the user\nSplit off the storage" in brief and '"key": "todo"' in brief
    lab.run_until(lambda: lab.approval("plan"))  # the same keys as before are no problem
    lab.nexus.decide(lab.approval("plan")["id"], False, "Fewer tasks")
    [run] = lab.run_until(lambda: [r for r in lab.runs("plan") if r["state"] == "running"])
    brief = (Path(run["workspace"]) / ".nexus" / "BRIEF.md").read_text()
    assert "## From the user\nSplit off the storage\n\nFewer tasks\n" in brief and brief.count('"key": "todo"') == 1
    lab.run_until(lambda: lab.approval("plan"))
    lab.nexus.cancel_task(lab.task("todo")["id"])
    lab.nexus.decide(lab.approval("plan")["id"], False)
    assert lab.objective(objective["id"])["state"] == "cancelled"  # without a comment, that is what it means


@pytest.mark.parametrize("case", ["nobody", "quota", "paid"])
def test_an_objective_says_why_nobody_plans_it(lab, user_repo, case):
    if case == "nobody":
        planned(lab, user_repo)
    else:
        planned(lab, user_repo, plan={}, billing="api" if case == "paid" else "none")
    if case == "quota":
        window = {"name": "five_hour", "used": 1.0, "resets_at": in_seconds(600)}
        with lab.store.write() as tx:
            record_quota(tx, "pool-planner", [window])
    for _ in range(3):
        lab.engine.tick()
    with lab.store.read() as tx:
        shown = queries.overview(tx)["objectives"][0]["why"]
    expected = {"nobody": "роль «планирование»", "quota": "лимиты исчерпаны до", "paid": "нужно ваше разрешение"}
    assert expected[case] in shown
    assert [e["type"] for e in lab.events("objective.waiting")] == ["objective.waiting"]  # said once, not every tick
    assert bool(lab.approval("spend")) == (case == "paid")


def test_the_user_learns_why_a_result_cannot_be_delivered(lab, objective, user_repo):
    """The repository was moved. Nothing is lost, and it goes on by itself once the repository is back."""
    lab.run_until(lambda: lab.approval("accept"))
    lab.nexus.decide(lab.approval("accept")["id"], True)
    moved = user_repo.rename(user_repo.with_name("elsewhere"))
    for _ in range(3):
        lab.engine.tick()
    with lab.store.read() as tx:
        found = queries.objective(tx, objective["id"])
    assert found["state"] == "acceptance" and "такого каталога нет" in found["why"]
    [error] = lab.events("engine.error")
    assert error["objective_id"] == objective["id"]
    with pytest.raises(NexusError, match="not a directory"):
        lab.nexus.create_objective(objective["project_id"], {"title": "Another one"})
    moved.rename(user_repo)
    assert lab.until_objective(objective["id"], "accepted")["note"] is None


def test_the_branch_of_a_project_can_be_changed(lab, objective, user_repo):
    run_git(user_repo, "branch", "-m", "main", "trunk")
    with pytest.raises(NexusError, match="no branch main"):
        lab.nexus.create_objective(objective["project_id"], {"title": "Another one"})
    with pytest.raises(NexusError, match="no branch mistyped"):
        lab.nexus.update_project(objective["project_id"], branch="mistyped")
    assert lab.nexus.update_project(objective["project_id"], branch="trunk")["default_branch"] == "trunk"
    assert lab.nexus.create_objective(objective["project_id"], {"title": "Another one"})["state"] == "planning"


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


def test_reopening_a_legacy_codex_pool_preserves_the_real_reset(lab):
    from nexus.engine.selection import pool_block
    from nexus.service import Nexus
    from nexus.util import from_epoch

    future = int(time.time()) + 3600
    past = future - 7200
    with lab.store.write() as tx:
        tx.update(
            db.pools,
            "pool-alpha",
            state="exhausted",
            resets_at=str(future),
            reset_source="reported",
            windows=[
                {"name": "five_hour", "used": 1.0, "resets_at": future},
                {"name": "expired", "used": 1.0, "resets_at": past},
                {"name": "seven_day", "used": 0.3, "resets_at": from_epoch(future + 1)},
            ],
        )
    reopened = Nexus(lab.config)
    with reopened.store.read() as tx:
        pool = queries.pool(tx.get(db.pools, "pool-alpha"))
    assert [w["current"] for w in pool["windows"]] == [True, False, True]
    assert pool_block(pool, 0.95) == ("quota", from_epoch(future))
    lab.engine.tick()
    with lab.store.read() as tx:
        assert tx.get(db.pools, "pool-alpha")["state"] == "exhausted"
    reopened.store.close()


def test_quota_updates_accept_mixed_reset_formats(lab):
    from nexus.util import from_epoch

    future = int(time.time()) + 3600
    with lab.store.write() as tx:
        tx.update(db.pools, "pool-alpha", state="exhausted", reset_source="assumed")
        record_quota(
            tx,
            "pool-alpha",
            [
                {"name": "five_hour", "used": 1.0, "resets_at": future},
                {"name": "seven_day", "used": 1.0, "resets_at": from_epoch(future + 1)},
            ],
        )
        pool = queries.pool(tx.get(db.pools, "pool-alpha"))
    assert pool["resets_at"] == from_epoch(future + 1)
    assert pool["windows"][0]["resets_at"] == from_epoch(future)


def test_drill_does_not_report_success_while_a_pause_is_pending(lab, objective):
    working(lab)
    run = lab.runs()[0]
    lab.nexus.set_held("objective", objective["id"], True)
    with pytest.raises(Conflict, match="running work"):
        lab.nexus.simulate_quota(run["id"])
    lab.run_until(lambda: lab.runs()[0]["state"] == "finished")
    assert lab.runs()[0]["outcome"] == "paused"
