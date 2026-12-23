"""Review findings about recovery and concurrency. Each test failed before its fix."""

from __future__ import annotations

import sys

import pytest

from lab import Lab
from nexus import demo
from nexus.agents.base import Launch
from nexus.agents.mock import MockAdapter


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
