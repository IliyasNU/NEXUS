"""Independent review: git plumbing, workspaces and the user's repository."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import run_git
from lab import Lab
from nexus.engine.handoff import write_private_files
from nexus.git import Hub
from nexus.util import NexusError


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


def test_a_link_in_place_of_the_private_directory_leads_nowhere(hub, tmp_path):
    """NEXUS writes the brief into `.nexus` itself, outside any sandbox. An agent must not choose where."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "context.json").write_text("precious\n")
    first = tmp_path / "first"
    hub.create_workspace(base_of(hub), first)
    (first / ".nexus").symlink_to(outside)
    tree, _ = hub.final_snapshot(first, tmp_path / "i", base_of(hub))
    commit = hub.commit(tree, [base_of(hub)], "run")
    assert ".nexus" not in hub.files(commit)  # private, whatever kind of file it is

    # Also when such a commit exists already, from an older version or a project of the user.
    run_git(first, "add", "-f", ".nexus")
    run_git(first, "commit", "-qm", "link")
    second = tmp_path / "second"
    run_git(tmp_path, "clone", "-q", str(first), str(second))
    write_private_files(second, {"kind": "work", "criteria": []}, "brief")
    assert [p.name for p in outside.iterdir()] == ["context.json"]
    assert (outside / "context.json").read_text() == "precious\n"
    assert (second / ".nexus" / "BRIEF.md").read_text() == "brief"


def test_links_inside_the_private_directory_are_not_written_through(tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("precious\n")
    workspace = tmp_path / "ws"
    (workspace / ".nexus").mkdir(parents=True)
    for name in ("BRIEF.md", "context.json", "PROGRESS.md"):
        (workspace / ".nexus" / name).symlink_to(outside)
    write_private_files(workspace, {"kind": "work", "criteria": []}, "brief")
    assert outside.read_text() == "precious\n"


def test_a_branch_that_is_gone_is_an_error_and_not_an_empty_project(hub, user_repo):
    """The user renamed the default branch. Starting from nothing would throw the whole work away."""
    run_git(user_repo, "branch", "-m", "main", "trunk")
    with pytest.raises(NexusError, match="has no branch main"):
        hub.import_source(user_repo, "main")


def test_a_result_is_not_called_published_while_it_cannot_be(tmp_path, user_repo, database_url):
    """A power failure can leave a ref lock in the hub. The work must wait, not count as delivered."""
    lab = Lab(tmp_path / "home", database_url)
    try:
        lab.agent("a")
        project = lab.nexus.add_project(user_repo)
        task = {"key": "one", "title": "One", "review": False}
        objective = lab.nexus.create_objective(project["id"], {"title": "Result", "tasks": [task]})
        lab.until_objective(objective["id"], "acceptance")
        lock = lab.nexus.hub(project["id"]).path / "refs" / "nexus" / "publish.lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.touch()
        lab.nexus.decide(lab.approval("accept")["id"], True)
        for _ in range(3):
            lab.engine.tick()
        assert lab.objective(objective["id"])["state"] == "acceptance"
        assert run_git(user_repo, "branch", "--list", "nexus/*") == ""
        lock.unlink()
        lab.until_objective(objective["id"], "accepted")
        assert run_git(user_repo, "branch", "--list", "nexus/result").strip() == "nexus/result"
    finally:
        lab.store.close()
