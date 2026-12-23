"""Independent review: git plumbing, workspaces and the user's repository."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import run_git
from nexus.git import Hub


@pytest.fixture
def hub(tmp_path: Path, user_repo: Path) -> Hub:
    hub = Hub(tmp_path / "hub.git")
    hub.create()
    hub.import_source(user_repo, "main")
    return hub


def base_of(hub: Hub) -> str:
    return hub.resolve("refs/nexus/source/main")


def test_writing_into_a_workspace_cannot_change_the_hub(hub, tmp_path):
    """A workspace belongs to an agent. Nothing in it may be the same file as something of NEXUS."""
    workspace = tmp_path / "ws"
    hub.create_workspace(base_of(hub), workspace)
    for path in (workspace / ".git" / "objects").rglob("*"):
        if path.is_file():
            path.chmod(0o644)
            with open(path, "r+b") as file:  # in place, as `truncate` or a careless tool would
                file.truncate(1)
    run_git(hub.path, "fsck", "--full")
    assert hub.read_file(base_of(hub), "README.md") == "# Sample\n"
