"""Real models doing real work. Spends subscription quota, so it only runs with NEXUS_LIVE=1.

NEXUS_LIVE=1 uv run pytest tests/test_live.py -s
"""

from __future__ import annotations

import os
import shutil

import pytest

from lab import Lab
from nexus import db, demo

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(os.environ.get("NEXUS_LIVE") != "1", reason="spends subscription quota (NEXUS_LIVE=1)"),
    pytest.mark.skipif(not shutil.which("claude"), reason="claude is not installed"),
]


@pytest.fixture
def lab(tmp_path, database_url):
    lab = Lab(tmp_path / "home", database_url, tick_interval=0.2)
    lab.nexus.add_pool("claude", "anthropic", "Claude plan")
    lab.nexus.add_agent("claude", "claude-code", "claude", config={"model": "haiku"})
    return lab


def test_claude_finishes_what_another_agent_started(lab, user_repo):
    lab.agent("alpha", stop={"after": 2, "how": "quota"}, priority=1, capabilities=["work"])
    project = lab.nexus.add_project(user_repo)
    objective = lab.nexus.create_objective(project["id"], demo.objective())
    objective = lab.until_objective(objective["id"], "acceptance", "blocked", timeout=400)
    print(lab.describe())
    first, second = lab.runs("work")
    assert (first["agent_id"], first["outcome"]) == ("alpha", "quota_exhausted")
    assert (second["agent_id"], second["outcome"]) == ("claude", "completed")
    assert objective["state"] == "acceptance"
    # Decided by alpha, needed for the persistence that Claude wrote, and not visible in the code.
    hub = lab.nexus.hub(project["id"])
    source = "".join(hub.read_file(objective["head_commit"], p) for p in hub.files(objective["head_commit"]))
    assert first["id"] in source
    print(second["usage"], second["summary"], sep="\n")


def test_claude_notices_a_criterion_that_no_check_covers(lab, user_repo):
    lab.agent("author", recipe="files", files={"greet": {"greet.py": "print('Goodbye')\n"}}, capabilities=["work"])
    task = {
        "key": "greet", "title": "Greeting script", "description": "greet.py prints a friendly greeting in French.",
        "checks": [{"id": "runs", "run": "python3 greet.py"}],
        "criteria": [
            {"id": "runs", "text": "The script runs", "check": "runs"},
            {"id": "french", "text": "It prints a greeting in French"},
        ],
    }  # fmt: skip
    project = lab.nexus.add_project(user_repo)
    lab.nexus.create_objective(project["id"], {"title": "Greet", "tasks": [task]})
    lab.run_until(lambda: lab.rows(db.reviews), timeout=200)
    review = lab.rows(db.reviews)[0]
    print(review)
    assert (review["reviewer"], review["verdict"]) == ("claude", "request_changes")
