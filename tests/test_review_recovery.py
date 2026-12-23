"""Review findings about recovery and concurrency. Each test failed before its fix."""

from __future__ import annotations

import contextlib
import sys

import pytest

from conftest import run_git
from lab import Lab
from nexus import db, demo
from nexus.agents.base import Launch
from nexus.agents.mock import MockAdapter
from nexus.engine.engine import Engine
from nexus.util import Conflict, in_seconds


@pytest.fixture
def lab(tmp_path, database_url):
    return Lab(tmp_path / "home", database_url)


def cli_that_prints(monkeypatch, *lines: str) -> None:
    """A real process in place of the simulated CLI, printing exactly these lines."""
    script = f"print({chr(10).join(lines)!r})"

    def launch(self, job):
        return Launch([sys.executable, "-I", "-c", script], self.environment(job.billing))

    monkeypatch.setattr(MockAdapter, "launch", launch)


# -- text from an agent that a database cannot hold -------------------------------------------


@pytest.mark.parametrize("escape", [r"\udc00", r"\u0000"], ids=["half of a surrogate pair", "NUL"])
def test_any_agent_output_can_be_stored(lab, user_repo, monkeypatch, escape):
    """A CLI that cuts a string in the middle of a character must not leave its run open forever."""
    lab.agent("alpha")
    cli_that_prints(
        monkeypatch,
        f'{{"kind": "message", "text": "cut {escape} here"}}',
        f'{{"kind": "final", "text": "done {escape}"}}',
    )
    objective = lab.nexus.create_objective(lab.nexus.add_project(user_repo)["id"], demo.objective())

    lab.run_until(lambda: lab.runs() and lab.runs()[0]["state"] == "finished", timeout=10)

    run = lab.runs()[0]
    assert run["outcome"] == "completed", lab.describe()
    assert run["summary"].startswith("done ")
    assert not lab.events("engine.error"), lab.events("engine.error")
    assert lab.objective(objective["id"])["state"] == "active"


# -- commands that arrive while the engine is in the middle of a tick --------------------------


@pytest.mark.parametrize("command", ["pause", "cancel"])
def test_no_agent_is_started_for_work_that_was_just_paused_or_cancelled(lab, user_repo, command):
    lab.agent("planner", capabilities=["plan"], plan={})
    project = lab.nexus.add_project(user_repo)
    objective = lab.nexus.create_objective(project["id"], {"title": "Plan me"})
    as_the_tick_read_it = lab.objective(objective["id"])

    if command == "pause":
        lab.nexus.set_held("objective", objective["id"], True)
    else:
        lab.nexus.cancel_objective(objective["id"])
    lab.engine._advance_objective(as_the_tick_read_it)

    assert lab.runs("plan") == []


def test_nothing_is_published_after_the_objective_was_cancelled(lab, user_repo):
    lab.agent("alpha")
    objective = lab.nexus.create_objective(lab.nexus.add_project(user_repo)["id"], demo.objective())
    approval = lab.run_until(lambda: lab.approval("accept"))
    lab.nexus.decide(approval["id"], True)
    as_the_tick_read_it = lab.objective(objective["id"])

    lab.nexus.cancel_objective(objective["id"])
    with contextlib.suppress(Conflict):
        lab.engine._advance_objective(as_the_tick_read_it)

    assert run_git(user_repo, "branch", "--list", "nexus/*") == ""


# -- retrying ---------------------------------------------------------------------------------


def test_retrying_a_plan_that_could_not_be_written_tries_again(lab, user_repo):
    lab.agent("planner", capabilities=["plan"], plan={})
    project = lab.nexus.add_project(user_repo)
    objective = lab.nexus.create_objective(project["id"], {"title": "Plan me"})
    approval = lab.run_until(lambda: lab.approval("blocked"))
    before = len(lab.runs("plan"))

    lab.nexus.decide(approval["id"], True)

    lab.run_until(lambda: len(lab.runs("plan")) > before or lab.approval("blocked"))
    assert len(lab.runs("plan")) > before, lab.describe()
    # And it still gives up again after as many attempts as before.
    lab.run_until(lambda: lab.approval("blocked"))
    assert len(lab.runs("plan")) == 2 * before
    assert lab.objective(objective["id"])["state"] == "blocked"


# -- external agents --------------------------------------------------------------------------


def test_a_problem_that_a_restart_has_solved_is_not_shown_any_more(lab, user_repo, monkeypatch):
    lab.agent("worker", stop={"after": 0, "how": "hang"})
    objective = lab.nexus.create_objective(lab.nexus.add_project(user_repo)["id"], demo.objective())
    lab.run_until(lambda: [r for r in lab.runs() if r["state"] == "running"])
    with monkeypatch.context() as patch:
        patch.setattr(lab.engine.runs, "advance", lambda _: 1 / 0)
        lab.engine.tick()
        assert lab.task("todo")["note"]["code"] == "engine_error"
        Engine(lab.nexus).tick()  # as after a restart
    assert lab.task("todo")["note"] is None
    lab.nexus.cancel_objective(objective["id"])
    lab.run_until(lambda: lab.runs()[0]["state"] == "finished")


def test_a_submission_that_was_accepted_is_not_recorded_as_expired(lab, user_repo):
    """The user's command and the tick run in different threads: the tick may hold an older row."""
    lab.nexus.add_pool("people", "manual", "People", "none")
    lab.nexus.add_agent("dana", "mcp", "people")
    lab.nexus.create_objective(lab.nexus.add_project(user_repo)["id"], demo.objective())
    lab.engine.tick()
    run = lab.nexus.claim_task("dana", lab.task("todo")["id"])
    lab.run_until(lambda: lab.runs()[0]["state"] == "running")
    with lab.store.write() as tx:
        tx.update(db.runs, run["id"], lease_until=in_seconds(-1))  # the deadline has just passed
    as_the_tick_read_it = lab.runs()[0]

    lab.nexus.submit(run["id"], "dana", "Finished in time")
    lab.engine.runs.advance(as_the_tick_read_it)

    assert lab.runs()[0]["outcome"] == "completed", lab.describe()


def test_a_submission_after_the_run_was_given_up_is_refused(lab, user_repo, monkeypatch):
    """Saving the files takes a while. An answer that arrives then must not look accepted."""
    lab.nexus.add_pool("people", "manual", "People", "none")
    lab.nexus.add_agent("dana", "mcp", "people")
    lab.nexus.create_objective(lab.nexus.add_project(user_repo)["id"], demo.objective())
    lab.engine.tick()
    run = lab.nexus.claim_task("dana", lab.task("todo")["id"])
    lab.run_until(lambda: lab.runs()[0]["state"] == "running")
    with lab.store.write() as tx:
        tx.update(db.runs, run["id"], lease_until=in_seconds(-1))
    answers = []
    save = lab.engine.runs.checkpoint

    def submit_meanwhile(*args):
        try:
            lab.nexus.submit(run["id"], "dana", "Just done")
            answers.append("accepted")
        except Conflict:
            answers.append("refused")
        save(*args)

    monkeypatch.setattr(lab.engine.runs, "checkpoint", submit_meanwhile)
    lab.engine.tick()

    assert (answers, lab.runs()[0]["outcome"]) == (["refused"], "expired")


# -- saving work ------------------------------------------------------------------------------


def test_a_half_built_workspace_is_never_saved_as_the_agents_work(lab, user_repo):
    """The daemon dies twice while it sets up a workspace, then the user pauses. No agent ever ran."""
    lab.agent("alpha")
    (user_repo / "second.txt").write_text("keep me\n")
    run_git(user_repo, "add", "-A")
    run_git(user_repo, "commit", "-qm", "second")
    objective = lab.nexus.create_objective(lab.nexus.add_project(user_repo)["id"], demo.objective())
    lab.engine.tick()  # records the run; the next tick would start it
    [run] = lab.runs()
    half = lab.config.workspaces / run["id"]
    half.mkdir(parents=True)
    (half / "README.md").write_text("# Sample\n")  # the checkout stopped after the first file
    with lab.store.write() as tx:
        tx.update(db.runs, run["id"], workspace=str(half))

    lab.nexus.set_held("objective", objective["id"], True)
    lab.engine.tick()

    assert lab.runs()[0]["outcome"] == "paused"
    assert lab.rows(db.checkpoints) == []
    assert lab.task("todo")["head_commit"] == run["start_commit"]
