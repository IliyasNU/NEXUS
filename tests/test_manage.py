"""Agents, pools and projects that come and go."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import run_git
from lab import Lab
from nexus import db, messages, queries
from nexus.db import metadata
from nexus.util import Conflict, NexusError, NotFound


@pytest.fixture
def lab(tmp_path, database_url):
    return Lab(tmp_path / "home", database_url)


def plan(key: str = "one", **task) -> dict:
    checks = [{"id": "there", "run": f"test -f {key}.txt"}]
    criteria = [{"id": "there", "text": f"{key}.txt exists", "check": "there"}]
    return {
        "title": f"Write {key}",
        "tasks": [{"key": key, "title": key, "checks": checks, "criteria": criteria, **task}],
    }


def writer(lab: Lab, name: str, *keys: str, **options) -> None:
    lab.agent(name, recipe="files", files={k: {f"{k}.txt": "x"} for k in keys}, **options)


def shown(lab: Lab, what: str) -> list[str]:
    with lab.store.read() as tx:
        return [row["id"] for row in queries.overview(tx)[what]]


def accepted(lab: Lab, project: dict, key: str, **task) -> dict:
    objective = lab.nexus.create_objective(project["id"], plan(key, **task))
    lab.nexus.decide(lab.run_until(lambda: lab.approval("accept"))["id"], True)
    return lab.until_objective(objective["id"], "accepted")


def test_a_removed_agent_stays_in_the_history(lab, user_repo):
    writer(lab, "old", "one")
    project = lab.nexus.add_project(user_repo)
    first = accepted(lab, project, "one")
    waiting = lab.nexus.create_objective(project["id"], {**plan("two", agent="old"), "autonomy": "manual"})
    lab.nexus.remove_agent("old")
    assert shown(lab, "agents") == [] and lab.task("two")["pinned_agent"] is None
    [released] = lab.events("task.reassigned")
    assert messages.event(released) == "Исполнителя выбирает NEXUS"
    with lab.store.read() as tx:
        assert {r["agent_id"] for r in queries.objective(tx, first["id"])["runs"]} == {"old", None}
    for refused in (lambda: lab.nexus.update_agent("old", priority=1), lambda: lab.nexus.remove_agent("old")):
        with pytest.raises(NotFound):
            refused()
    with pytest.raises(NotFound):
        lab.nexus.create_objective(project["id"], plan("three", agent="old"))

    lab.nexus.remove_pool("pool-old")
    writer(lab, "old", "two", priority=3)  # the same names, with other settings
    assert (shown(lab, "agents"), shown(lab, "pools")) == (["old"], ["pool-old"])
    lab.nexus.decide(lab.approval("plan")["id"], True)
    lab.nexus.decide(lab.run_until(lambda: lab.approval("review"))["id"], True)
    lab.until_objective(waiting["id"], "acceptance")


def test_what_is_in_use_cannot_be_removed(lab, user_repo):
    lab.agent("busy", stop={"after": 0, "how": "hang"})
    project = lab.nexus.add_project(user_repo)
    objective = lab.nexus.create_objective(project["id"], plan())
    lab.run_until(lambda: [r for r in lab.runs() if r["state"] == "running"])
    with pytest.raises(Conflict, match="is working"):
        lab.nexus.remove_agent("busy")
    with pytest.raises(Conflict, match="busy"):
        lab.nexus.remove_pool("pool-busy")
    with pytest.raises(Conflict, match="not finished"):
        lab.nexus.remove_project(project["id"])
    lab.nexus.cancel_objective(objective["id"])
    with pytest.raises(Conflict, match="still stopping"):
        lab.nexus.remove_project(project["id"])
    lab.run_until(lambda: lab.runs()[0]["state"] == "finished")
    lab.nexus.remove_project(project["id"])


def test_a_pool_that_comes_back_has_no_money(lab):
    lab.nexus.add_pool("api", "anthropic", "API", "api")
    lab.nexus.authorize_spending("api", 5)
    assert lab.nexus.update_pool("api", " Work API ")["label"] == "Work API"
    lab.nexus.remove_pool("api")
    with pytest.raises(NotFound):
        lab.nexus.authorize_spending("api", 5)
    assert lab.nexus.add_pool("api", "anthropic", "API", "api")["authorized_usd"] == 0
    with pytest.raises(Conflict):
        lab.nexus.add_pool("api", "anthropic", "API", "api")


def test_the_setup_comes_from_the_lock_files(lab, user_repo):
    (user_repo / "package-lock.json").write_text("{}")
    (user_repo / "docs").mkdir()
    (user_repo / "docs" / "yarn.lock").write_text("")  # of something else
    run_git(user_repo, "add", "-A")
    run_git(user_repo, "commit", "-qm", "locks")
    project = lab.nexus.add_project(user_repo)
    assert project["settings"]["setup"] == ["npm ci"]
    lab.agent("planner", capabilities=["plan"], stop={"after": 0, "how": "hang"}, delay=60)
    lab.nexus.create_objective(project["id"], {"title": "Something"})
    [run] = lab.run_until(lambda: [r for r in lab.runs("plan") if r["state"] == "running"])
    assert "prepared with `npm ci`" in (Path(run["workspace"]) / ".nexus" / "BRIEF.md").read_text()
    lab.nexus.cancel_objective(run["objective_id"])
    lab.run_until(lambda: lab.runs("plan")[0]["state"] == "finished")
    lab.nexus.remove_project(project["id"])
    assert lab.nexus.add_project(user_repo, settings={"setup": ["true"]})["settings"]["setup"] == ["true"]


def test_a_project_can_begin_with_nexus(lab, tmp_path):
    writer(lab, "worker", "one")
    project = lab.nexus.add_project(tmp_path / "new" / "app", create=True)
    done = accepted(lab, project, "one")
    repo = tmp_path / "new" / "app"
    run_git(repo, "merge", "-q", done["published_branch"])  # as the dashboard suggests
    assert (repo / "one.txt").read_text() == "x"
    with pytest.raises(NexusError, match="already"):
        lab.nexus.add_project(repo, name="again", create=True)
    for wrong in ({"path": tmp_path / "second", "name": "app"}, {"path": lab.config.home / "second"}):
        with pytest.raises(NexusError):
            lab.nexus.add_project(**wrong, create=True)
        assert not wrong["path"].exists()
    assert lab.nexus.add_project(tmp_path / "third", branch="dev", create=True)["default_branch"] == "dev"


def test_a_project_can_be_renamed_and_moved(lab, user_repo, tmp_path):
    project = lab.nexus.add_project(user_repo)
    other = tmp_path / "other"
    other.mkdir()
    run_git(other, "init", "-q", "-b", "main")
    run_git(other, "-c", "user.name=D", "-c", "user.email=d@example.com", "commit", "-qm", "x", "--allow-empty")
    lab.nexus.add_project(other)
    with pytest.raises(Conflict):
        lab.nexus.update_project(project["id"], name="other")
    moved = user_repo.rename(tmp_path / "elsewhere")
    with pytest.raises(NexusError, match="not a directory"):
        lab.nexus.create_objective(project["id"], plan())
    lab.nexus.remove_project(next(p["id"] for p in lab.rows(db.projects) if p["name"] == "other"))
    with pytest.raises(NexusError, match="another repository"):
        lab.nexus.update_project(project["id"], path=other)
    changed = lab.nexus.update_project(project["id"], name="shop", path=moved)
    assert (changed["name"], changed["repo_path"]) == ("shop", str(moved))
    writer(lab, "worker", "one")
    assert f"nexus/{accepted(lab, project, 'one')['published_branch'].split('/')[1]}" in run_git(moved, "branch")


def test_a_removed_project_leaves_nothing_but_the_repository(lab, user_repo, tmp_path):
    writer(lab, "worker", "one", "two", capabilities=["work"])
    lab.agent("critic", capabilities=["review"])
    kept = lab.nexus.add_project(run_git(tmp_path, "clone", "-q", str(user_repo), "kept") or tmp_path / "kept")
    gone = lab.nexus.add_project(user_repo)
    for project, key in ((kept, "one"), (gone, "two")):
        objective = accepted(lab, project, key, review=True)
        lab.nexus.remember(project["id"], "decision", f"About {key}", objective_id=objective["id"])
    files = {path for place in ("hubs", "runs", "assets") for path in (lab.config.home / place).iterdir()}
    before = {table.name: len(lab.rows(table)) for table in metadata.sorted_tables if "id" in table.c}
    lab.nexus.remove_project(gone["id"])
    left = {table.name: len(lab.rows(table)) for table in metadata.sorted_tables if "id" in table.c}
    # Both projects have seen the same, so half of everything is gone.
    halved = ("projects", "objectives", "tasks", "runs", "handoffs", "verifications", "reviews", "memory", "approvals")
    assert {name: left[name] * 2 for name in halved} == {name: before[name] for name in halved}
    remaining = {path for place in ("hubs", "runs", "assets") for path in (lab.config.home / place).iterdir()}
    assert remaining < files and lab.nexus.hub(kept["id"]).path in remaining
    assert len(list(lab.config.runs.iterdir())) == left["runs"]
    assert "nexus/write-two" in run_git(user_repo, "branch")
    assert [p["name"] for p in lab.rows(db.projects)] == ["kept"]


def test_an_objective_in_which_nothing_can_happen_says_so(lab, user_repo):
    writer(lab, "only", "one")
    project = lab.nexus.add_project(user_repo)
    lab.nexus.update_agent("only", enabled=False)
    checks = [{"id": "there", "run": "test -f one.txt && test -f two.txt"}]
    spec = {"title": "O", "tasks": [{"key": "one", "title": "One", "checks": checks}]}
    objective = lab.nexus.create_objective(project["id"], spec)

    def shown() -> dict:
        with lab.store.read() as tx:
            [row] = queries.overview(tx)["objectives"]
            alone = queries.objective(tx, row["id"])
            assert (alone["why"], alone["waits"]) == (row["why"], row["waits"])
            return row

    lab.run_until(lambda: lab.task("one")["note"])
    assert shown()["waits"] and shown()["why"] == "one: нет подходящего агента"
    lab.nexus.update_agent("only", enabled=True)
    lab.run_until(lambda: lab.task("one")["state"] == "running")
    assert not shown()["waits"] and shown()["why"] == ""
    request = lab.run_until(lambda: lab.approval("blocked"))
    assert shown()["waits"] and shown()["why"] == "one: три запуска подряд ничего не изменили"
    with lab.store.read() as tx:
        [help_wanted] = queries.approvals(tx)
    assert [x["run"] for x in help_wanted["failing"]] == ["test -f one.txt && test -f two.txt"]
    lab.nexus.decide(request["id"], False)
    assert not shown()["waits"]
    assert lab.objective(objective["id"])["state"] == "active"

    lab.nexus.cancel_objective(objective["id"])
    one = {"key": "one", "title": "One", "review": True}
    second = lab.nexus.create_objective(project["id"], {"title": "Second", "tasks": [one]})["id"]
    lab.run_until(lambda: lab.approval("review"))  # nobody else could look at it

    def why() -> str:
        with lab.store.read() as tx:
            return queries.objective(tx, second)["why"]

    assert why() == "one: нужно ваше решение"
    lab.nexus.set_held("task", lab.rows(db.tasks, db.tasks.c.objective_id == second)[0]["id"], True)
    assert why() == "one: на паузе"


def test_what_the_user_has_approved_counts_as_met(lab, user_repo):
    writer(lab, "only", "one")
    criteria = [{"id": "there", "text": "It is there", "check": "there"}, {"id": "nice", "text": "It reads well"}]
    task = {"key": "one", "title": "One", "checks": [{"id": "there", "run": "test -f one.txt"}], "criteria": criteria}
    objective = lab.nexus.create_objective(lab.nexus.add_project(user_repo)["id"], {"title": "O", "tasks": [task]})
    request = lab.run_until(lambda: lab.approval("review"))

    def statuses() -> list[str]:
        with lab.store.read() as tx:
            return [c["status"] for c in queries.objective(tx, objective["id"])["tasks"][0]["criteria"]]

    with lab.store.read() as tx:
        assert queries.approvals(tx)[0]["judge"] == ["It reads well"]  # the other one has a command
    assert statuses() == ["passed", "unverified"]
    lab.nexus.decide(request["id"], True, "Fine")
    lab.until_objective(objective["id"], "acceptance")
    assert statuses() == ["passed", "passed"]


def test_standstill_and_criteria_edge_cases(lab, user_repo):
    writer(lab, "alpha", "one", "two")
    lab.agent("reviewer", capabilities=["review"], priority=1)
    project = lab.nexus.add_project(user_repo)
    spec = {
        "title": "Edge",
        "tasks": [
            {"key": "a", "title": "A", "review": True},
            {"key": "b", "title": "B", "review": True},
        ],
    }
    obj = lab.nexus.create_objective(project["id"], spec)
    ta, tb = lab.rows(db.tasks, db.tasks.c.objective_id == obj["id"], order=db.tasks.c.key)

    def shown(oid: str = obj["id"]) -> dict:
        with lab.store.read() as tx:
            one = queries.objective(tx, oid)
            [listed] = [x for x in queries.overview(tx)["objectives"] if x["id"] == oid]
            assert (one["waits"], one["why"]) == (listed["waits"], listed["why"])
            return one

    # 1. Task in reviewing paused with no active run and no approval must report paused.
    with lab.store.write() as tx:
        tx.update(db.tasks, ta["id"], state="reviewing", held=True)
        tx.update(db.tasks, tb["id"], state="reviewing", held=True)
    assert shown()["waits"] and shown()["why"] == "a: на паузе"

    # 2. Task in reviewing waiting on reviewer quota must report quota standstill.
    with lab.store.write() as tx:
        tx.update(db.tasks, ta["id"], held=False, note={"code": "quota", "until": "2030-01-01T00:00:00.000000Z"})
    assert shown()["waits"] and "лимиты исчерпаны" in shown()["why"]

    # 3. Pending review approval must supersede stale note on that task.
    with lab.store.write() as tx:
        tx.insert(
            db.approvals,
            id="apr_revtest1",
            kind="review",
            subject=f"task:{ta['id']}",
            title="Review a",
            detail={"why": "no_independent_agent"},
            state="pending",
            project_id=project["id"],
            objective_id=obj["id"],
            task_id=ta["id"],
            created_at="2026-01-01T00:00:00.000000Z",
        )
    assert shown()["waits"] and shown()["why"] == "a: нужно ваше решение"

    # 4. Decision needed on later task B must outrank passive quota wait on earlier task A.
    with lab.store.write() as tx:
        tx.update(db.approvals, "apr_revtest1", state="withdrawn")
        tx.update(db.tasks, tb["id"], held=False)
        tx.insert(
            db.approvals,
            id="apr_revtest2",
            kind="review",
            subject=f"task:{tb['id']}",
            title="Review b",
            detail={"why": "no_independent_agent"},
            state="pending",
            project_id=project["id"],
            objective_id=obj["id"],
            task_id=tb["id"],
            created_at="2026-01-01T00:00:00.000000Z",
        )
    assert shown()["waits"] and shown()["why"] == "b: нужно ваше решение"

    # 5. engine_error on a task with no active run must count as standstill.
    with lab.store.write() as tx:
        tx.update(db.approvals, "apr_revtest2", state="withdrawn")
        tx.update(db.tasks, tb["id"], held=True)
        tx.update(db.tasks, ta["id"], state="ready", note={"code": "engine_error", "error": "hub crashed"})
    assert shown()["waits"] and "hub crashed" in shown()["why"]

    # 6. Approved non-check criterion must NOT stay passed when merge_parent is set (requeued after conflict).
    commit = lab.objective(obj["id"])["base_commit"]
    with lab.store.write() as tx:
        tx.update(
            db.tasks,
            ta["id"],
            head_commit=commit,
            merge_parent="f" * 40,
            criteria=[{"id": "style", "text": "Reads well", "check": None}],
        )
        tx.insert(
            db.reviews,
            id="rev_merge001",
            task_id=ta["id"],
            reviewer="reviewer",
            independence="other_provider",
            commit_sha=commit,
            verdict="approve",
            summary="ok",
            findings=[],
            created_at="2026-01-01T00:00:00.000000Z",
        )
    task_a = next(t for t in shown()["tasks"] if t["id"] == ta["id"])
    assert task_a["criteria"][0]["status"] == "unverified"
