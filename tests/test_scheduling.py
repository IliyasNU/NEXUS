"""Several agents at once: dependencies, scopes, limits, and putting the results together."""

from __future__ import annotations

import re
import threading
from pathlib import Path

import pytest

from conftest import run_git
from lab import Lab
from nexus import db
from nexus.engine import engine, handoff
from nexus.git import Hub
from nexus.messages import label


@pytest.fixture
def lab(tmp_path, database_url):
    return Lab(tmp_path / "home", database_url)


def task(key: str, *depends_on: str, **more) -> dict:
    check = {"id": "file", "run": f"test -f {key}.txt"}
    criteria = [{"id": "file", "text": f"{key}.txt exists", "check": "file"}]
    return {
        "key": key,
        "title": f"Write {key}",
        "depends_on": list(depends_on),
        "checks": [check],
        "criteria": criteria,
        **more,
    }


def files(*keys: str) -> dict:
    return {key: {f"{key}.txt": f"{key}\n"} for key in keys}


def start(lab: Lab, repo, tasks: list[dict], **more) -> dict:
    project = lab.nexus.add_project(repo)
    return lab.nexus.create_objective(project["id"], {"title": "Many files", "tasks": tasks, **more})


def hub_files(lab: Lab, objective: dict) -> list[str]:
    return lab.nexus.hub(objective["project_id"]).files(objective["head_commit"])


def overlap(a: dict, b: dict) -> bool:
    return a["started_at"] < b["finished_at"] and b["started_at"] < a["finished_at"]


def test_a_diamond_runs_in_order_and_in_parallel(lab, user_repo):
    everything = files("base", "left", "right", "top")
    for name in ("alpha", "beta"):
        lab.agent(name, recipe="files", files=everything, delay=0.3)
    spec = [task("base"), task("left", "base"), task("right", "base"), task("top", "left", "right")]
    objective = start(lab, user_repo, spec)
    objective = lab.until_objective(objective["id"], "acceptance")

    runs = {next(t["key"] for t in lab.rows(db.tasks) if t["id"] == r["task_id"]): r for r in lab.runs()}
    assert len(lab.runs()) == 4
    assert overlap(runs["left"], runs["right"])
    assert runs["base"]["finished_at"] < min(runs["left"]["created_at"], runs["right"]["created_at"])
    assert max(runs["left"]["finished_at"], runs["right"]["finished_at"]) < runs["top"]["created_at"]
    assert hub_files(lab, objective) == ["README.md", "base.txt", "left.txt", "right.txt", "top.txt"]
    # Each task is one commit on a straight line.
    log = lab.nexus.hub(objective["project_id"])._git("log", "--format=%s %p", objective["head_commit"])
    assert len(log.splitlines()) == 5 and all(len(line.split()) == 3 for line in log.splitlines()[:4])


def test_overlapping_scopes_run_one_after_the_other(lab, user_repo):
    for name in ("alpha", "beta"):
        lab.agent(name, recipe="files", files=files("a", "b"), delay=0.1)
    objective = start(lab, user_repo, [task("a", paths=["docs/**"]), task("b", paths=["docs/b.md"])])
    lab.until_objective(objective["id"], "acceptance")
    first, second = lab.runs()
    assert first["finished_at"] < second["created_at"]
    assert any(e["data"]["code"] == "scope" for e in lab.events("task.waiting"))


def test_limit_on_parallel_runs(tmp_path, database_url, user_repo):
    lab = Lab(tmp_path / "home", database_url, max_parallel_runs=1)
    for name in ("alpha", "beta"):
        lab.agent(name, recipe="files", files=files("a", "b"), delay=0.1)
    objective = start(lab, user_repo, [task("a"), task("b")])
    lab.until_objective(objective["id"], "acceptance")
    first, second = lab.runs()
    assert not overlap(first, second)


def test_conflicting_results_are_merged_by_an_agent(lab, user_repo):
    """Both tasks change the same file. The second to finish has to combine the two versions."""
    shared = {"a": {"shared.txt": "from a\n"}, "b": {"shared.txt": "from b\n"}}
    for name in ("alpha", "beta"):
        lab.agent(name, recipe="files", files=shared, delay=0.1)

    def both(key: str) -> dict:
        return task(key, checks=[{"id": "file", "run": f"grep -q 'from {key}' shared.txt"}])

    objective = start(lab, user_repo, [both("a"), both("b")])
    objective = lab.until_objective(objective["id"], "acceptance")
    [conflict] = lab.events("integration.conflict")
    assert conflict["data"]["files"] == ["shared.txt"]
    text = lab.nexus.hub(objective["project_id"]).read_file(objective["head_commit"], "shared.txt")
    assert sorted(text.split("\n")) == ["", "from a", "from b"]
    # The check of the task that landed first was repeated on the combination.
    merged = lab.rows(db.verifications, db.verifications.c.purpose == "merge")
    assert merged[-1]["passed"] and len(merged[-1]["results"]) == 2


def test_a_choice_between_two_versions_is_explained_and_reviewed(lab, user_repo):
    """One task deletes a file and another one changes it. Git has no text to put markers in, so nothing in
    the result shows whether anybody noticed, and the work of one side could be dropped in silence."""
    (user_repo / "old.txt").write_text("one\n")
    run_git(user_repo, "add", "-A")
    run_git(user_repo, "commit", "-qm", "old")
    work = {"a": {"old.txt": None, "a.txt": "x"}, "b": {"old.txt": "two\n", "b.txt": "x"}}
    for name in ("alpha", "beta"):
        lab.agent(name, recipe="files", files=work, delay=0.1, capabilities=["work"])
    lab.agent("critic", capabilities=["review"], delay=0.5)
    objective = start(lab, user_repo, [task("a"), task("b")])
    [review] = lab.run_until(lambda: [r for r in lab.runs("review") if r["state"] == "running"])
    workspace = Path(review["workspace"])
    [line] = [x for x in (workspace / ".nexus" / "BRIEF.md").read_text().splitlines() if x.startswith("- old.txt")]
    reviewed = next(t["key"] for t in lab.rows(db.tasks) if t["id"] == review["task_id"])
    deleted, changed = ("this task", "the other work") if reviewed == "a" else ("the other work", "this task")
    assert f"in {deleted} not there" in line
    [show] = re.findall(rf"in {changed} `git (show \S+)`", line)
    assert run_git(workspace, *show.split()) == "two\n"  # the reviewer can do what the brief says
    lab.until_objective(objective["id"], "acceptance")

    [merging] = [h["packet"] for h in lab.rows(db.handoffs) if h["reason"] != "start"]
    assert line in handoff.render(merging, []) and merging["workspace"]["conflicts"] == []


def test_a_picture_that_two_tasks_changed_has_no_markers(lab, user_repo, tmp_path):
    hub = lab.nexus.hub(lab.nexus.add_project(user_repo)["id"])
    base, commits = hub.resolve("refs/nexus/source/main"), []
    for name in ("one", "two"):
        hub.create_workspace(base, tmp_path / name)
        (tmp_path / name / "logo.png").write_bytes(b"\0" + name.encode())
        commits.append(hub.commit(hub.snapshot(tmp_path / name, tmp_path / f"{name}.index", base), [base], name))
    merge = hub.merge(*commits)
    assert merge.conflicts == ["logo.png"] and handoff.unresolved_conflicts(hub, merge.tree, merge.conflicts) == []
    assert handoff.choices(hub, merge.conflicts, *commits) == [
        {"path": "logo.png", "task": commits[0], "other": commits[1]}
    ]


def test_a_combination_that_breaks_a_check_goes_back(lab, user_repo):
    """No textual conflict, but together the two results are wrong: at most one of the files may exist."""
    lab.agent("alpha", recipe="files", files=files("a", "b"), delay=0.05)
    lab.agent("beta", recipe="files", files=files("a", "b"), delay=0.05)

    def alone(key: str, other: str) -> dict:
        checks = [{"id": "file", "run": f"test -f {key}.txt"}, {"id": "alone", "run": f"test ! -f {other}.txt"}]
        return task(key, checks=checks)

    start(lab, user_repo, [alone("a", "b"), alone("b", "a")])
    lab.run_until(lambda: any(t["feedback"].get("failing") for t in lab.rows(db.tasks)))
    loser = next(t for t in lab.rows(db.tasks) if t["feedback"].get("failing"))
    winner = next(t for t in lab.rows(db.tasks) if t["id"] != loser["id"])
    assert winner["state"] == "done"
    ids = {f["id"] for f in loser["feedback"]["failing"]}
    assert ids == {"a:alone", "b:alone"}
    handoff = lab.run_until(
        lambda: lab.rows(db.handoffs, db.handoffs.c.task_id == loser["id"], db.handoffs.c.reason != "start")
    )[0]
    assert {f["id"] for f in handoff["packet"]["failing_checks"]} == ids
    assert handoff["packet"]["workspace"]["merged_with"] == winner["result_commit"]


def test_final_checks_lead_to_a_repair_task_and_then_to_the_human(lab, user_repo):
    lab.agent("alpha", recipe="files", files=files("a"))
    objective = start(lab, user_repo, [task("a")], checks=[{"id": "whole", "run": "echo missing part; test -f b.txt"}])
    approval = lab.run_until(lambda: lab.approval("blocked"))
    repair = lab.task("fix-1")
    assert "missing part" in repair["description"]
    assert repair["title"] == label("followup", "fix")
    assert repair["checks"][0]["run"] == "echo missing part; test -f b.txt"
    assert approval["task_id"] == repair["id"]
    assert lab.objective(objective["id"])["state"] == "active"


def test_preference_goes_to_priority_then_skills_then_headroom(lab, user_repo):
    lab.agent("plain", recipe="files", files=files("a"))
    lab.agent("skilled", recipe="files", files=files("a"), capabilities=["work", "python"])
    objective = start(lab, user_repo, [task("a", needs=["python"])])
    lab.until_objective(objective["id"], "acceptance")
    [run] = lab.runs()
    assert run["agent_id"] == "skilled"
    [created] = [e for e in lab.events("run.created") if e["data"]["kind"] == "work"]
    plain, skilled = sorted(created["data"]["candidates"], key=lambda c: c["agent_id"])
    assert skilled["score"] > plain["score"] and (plain["skills"], skilled["skills"]) == (0, 1)
    assert (skilled["passed"], skilled["tried"], skilled["headroom"]) == (0, 0, None)  # not known yet, so not a number


def test_work_that_nothing_checks_says_nothing_about_an_agent(lab, user_repo):
    lab.agent("worker", recipe="files", files=files("a", "b", "c"), capabilities=["work"])
    lab.agent("critic", capabilities=["review"], verdicts=["approve"])
    unchecked = {"key": "a", "title": "Write a"}
    objective = start(lab, user_repo, [unchecked, task("b", "a"), task("c", "b")])
    lab.until_objective(objective["id"], "acceptance")
    created = [e["data"] for e in lab.events("run.created") if e["data"]["kind"] == "work"]
    chosen = [next(c for c in data["candidates"] if c["agent_id"] == "worker") for data in created]
    assert [(c["passed"], c["tried"]) for c in chosen] == [(0, 0), (0, 0), (1, 1)]


def test_an_agent_that_failed_twice_is_not_asked_again_first(lab, user_repo):
    lab.agent("favourite", priority=9, stop={"after": 0, "how": "fail"})
    lab.agent("other", recipe="files", files=files("a"))
    objective = start(lab, user_repo, [task("a")])
    lab.until_objective(objective["id"], "acceptance")
    assert [r["agent_id"] for r in lab.runs()] == ["favourite", "favourite", "other"]


def test_a_large_repository_keeps_nobody_waiting(lab, user_repo, monkeypatch):
    """Git may need half a minute to write the files of a workspace. Meanwhile others have to be stopped in time."""
    monkeypatch.setattr(engine, "PATIENCE", 0.1)
    lab.agent("sleeper", stop={"after": 0, "how": "hang"}, priority=1)
    lab.agent("worker", recipe="files", files=files("b"))
    start(lab, user_repo, [task("a", agent="sleeper"), task("b", "a", agent="worker"), task("c", agent="worker")])
    lab.run_until(lambda: [r for r in lab.runs() if r["agent_id"] == "sleeper" and r["state"] == "running"])
    lab.run_until(lambda: lab.task("c")["state"] == "running")
    written, begun = Hub.create_workspace, threading.Event()
    go_on = threading.Event()

    def slowly(hub, *args):
        begun.set()
        assert go_on.wait(30)
        written(hub, *args)

    monkeypatch.setattr(Hub, "create_workspace", slowly)
    other = lab.nexus.create_objective(lab.rows(db.projects)[0]["id"], {"title": "Other", "tasks": [task("b")]})
    lab.nexus.update_agent("worker", max_parallel=2)
    lab.run_until(begun.is_set)
    lab.nexus.set_held("task", lab.task("a")["id"], True)
    lab.run_until(lambda: lab.runs()[0]["outcome"] == "paused")
    assert not go_on.is_set()
    go_on.set()
    lab.until_objective(other["id"], "acceptance")
