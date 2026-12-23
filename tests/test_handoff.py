"""Milestone 1: one agent starts a project, is cut off, and another one finishes it."""

from __future__ import annotations

import pytest

from conftest import run_git
from lab import Lab
from nexus import db, demo


@pytest.fixture
def lab(tmp_path, database_url):
    return Lab(tmp_path / "home", database_url)


def result_file(lab: Lab, objective: dict, path: str) -> str:
    return lab.nexus.hub(objective["project_id"]).read_file(objective["head_commit"], path)


def test_second_agent_finishes_what_the_first_one_started(lab, user_repo):
    lab.agent("alpha", stop={"after": 2, "how": "quota"}, priority=1)
    lab.agent("beta")
    project = lab.nexus.add_project(user_repo)
    objective = lab.nexus.create_objective(project["id"], demo.objective())
    objective = lab.until_objective(objective["id"], "acceptance")

    first, second = lab.runs("work")
    assert (first["agent_id"], first["outcome"]) == ("alpha", "quota_exhausted")
    assert (second["agent_id"], second["outcome"]) == ("beta", "completed")
    assert second["start_commit"] == first["end_commit"] != first["start_commit"]

    # What beta was given: verified facts, not a conversation.
    [start, handoff] = lab.rows(db.handoffs)
    assert (start["reason"], handoff["reason"]) == ("start", "quota_exhausted")
    packet = handoff["packet"]
    status = {c["id"]: c["status"] for c in packet["criteria"]}
    assert status == {"add": "passed", "list": "passed", "done": "failed", "delete": "failed", "persist": "failed"}
    assert packet["history"][0]["outcome"] == "quota_exhausted"

    # A decision that is nowhere in the code reached beta and was followed.
    source = result_file(lab, objective, "todo/store.py")
    assert f"'format': '{first['id']}'" in source

    # Beta only did what was left, and alpha's work was not touched twice.
    done_by = [
        e["text"]
        for r in (first, second)
        for e in lab.rows(db.run_events, db.run_events.c.run_id == r["id"], order=db.run_events.c.seq)
        if e["kind"] == "tool"
    ]
    assert done_by == ["implement add", "implement list", "implement done", "implement delete", "implement persist"]

    # The verdict is NEXUS's own, on the final commit.
    final = lab.rows(db.verifications, db.verifications.c.purpose == "objective")[-1]
    assert final["passed"] and final["commit_sha"] == objective["head_commit"]

    # The exhausted pool is recorded with the time the provider reported.
    with lab.store.read() as tx:
        pool = tx.get(db.pools, "pool-alpha")
    assert (pool["state"], pool["reset_source"]) == ("exhausted", "reported")

    # Nothing reaches the user's repository before they accept.
    assert run_git(user_repo, "branch", "--list", "nexus/*") == ""
    lab.nexus.decide(lab.approval("accept")["id"], True)
    objective = lab.until_objective(objective["id"], "accepted")
    assert objective["published_branch"] == "nexus/command-line-todo-list"
    log = run_git(user_repo, "log", "--format=%an <%ae>|%s", "main..nexus/command-line-todo-list")
    assert log.splitlines() == ["Dana User <dana@example.com>|Implement the todo list"]
    assert run_git(user_repo, "status", "--porcelain") == ""
