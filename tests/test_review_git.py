"""Independent review: git plumbing, workspaces and the user's repository."""

from __future__ import annotations

import os
import shutil
import time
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


def test_a_lock_left_by_a_power_failure_goes_away(tmp_path, user_repo, database_url):
    lab = Lab(tmp_path / "home", database_url)
    try:
        hub = lab.nexus.hub(lab.nexus.add_project(user_repo)["id"]).path
        left, held = hub / "refs" / "nexus" / "objectives" / "head.lock", hub / "packed-refs.lock"
        left.parent.mkdir(parents=True)
        for lock in (left, held):
            lock.touch()
        os.utime(left, (time.time() - 120,) * 2)
        lab.engine.tick()
        assert not left.exists() and held.exists()  # the second may belong to a git that is running
    finally:
        lab.store.close()


def test_merging_keeps_files_that_the_merged_work_added_even_if_they_are_ignored_here(tmp_path, database_url):
    """One task adds `local.env`, the other one an ignore rule for it. Resolving must not delete the file."""
    repo = tmp_path / "repo"
    repo.mkdir()
    run_git(repo, "init", "-q", "-b", "main")
    (repo / "shared.txt").write_text("base\n")
    (repo / ".gitignore").write_text("*.log\n")
    run_git(repo, "add", "-A")
    run_git(repo, "-c", "user.name=u", "-c", "user.email=u@localhost", "commit", "-qm", "first")
    lab = Lab(tmp_path / "home", database_url)
    try:
        first = {"shared.txt": "from the first\n", "local.env": "A=1\n"}
        second = {"shared.txt": "from the second\n", ".gitignore": "*.log\n*.env\n"}
        lab.agent("adds", recipe="files", files={"one": first})
        lab.agent("ignores", recipe="files", files={"two": second}, delay=0.5)
        project = lab.nexus.add_project(repo)
        tasks = [
            {"key": "one", "title": "One", "review": False, "agent": "adds"},
            {"key": "two", "title": "Two", "review": False, "agent": "ignores"},
        ]
        for task in tasks:
            task["criteria"] = [{"id": "c", "text": "the files are written"}]
        objective = lab.nexus.create_objective(project["id"], {"title": "Both", "tasks": tasks})
        lab.run_until(lambda: lab.task("two")["state"] in ("done", "blocked"))
        hub = lab.nexus.hub(project["id"])
        head = lab.objective(objective["id"])["head_commit"]
        assert lab.events("integration.conflict"), lab.describe()  # the case under test
        assert "local.env" in hub.files(head), lab.describe()
    finally:
        lab.store.close()


def test_publishing_does_not_start_maintenance_in_the_users_repository(hub, tmp_path, user_repo):
    """`git fetch` may repack and prune afterwards. NEXUS hides the user's global settings from git,
    so this could remove things that the user's configuration keeps."""
    run_git(user_repo, "config", "gc.auto", "1")  # as if the repository had collected enough loose objects
    run_git(user_repo, "config", "gc.autoDetach", "false")
    files = tmp_path / "blobs"
    files.mkdir()
    for number in range(2000):
        (files / str(number)).write_text(f"{number}\n")
    run_git(user_repo, "hash-object", "-w", *(str(f) for f in files.iterdir()))
    workspace = tmp_path / "ws"
    hub.create_workspace(base_of(hub), workspace)
    (workspace / "new.py").write_text("x = 1\n")
    commit = hub.commit(hub.snapshot(workspace, tmp_path / "i", base_of(hub)), [base_of(hub)], "new")
    hub.publish(user_repo, commit, "nexus/result")
    assert run_git(user_repo, "rev-parse", "nexus/result").strip() == commit
    assert not list((user_repo / ".git" / "objects" / "pack").iterdir())  # nothing was repacked or pruned


def test_personal_git_ignore_rules_do_not_drop_work(hub, tmp_path, monkeypatch):
    """Git reads ~/.config/git/ignore even with the global config switched off."""
    config = tmp_path / "home" / ".config" / "git"
    config.mkdir(parents=True)
    (config / "ignore").write_text("notes.txt\n")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    workspace = tmp_path / "ws"
    hub.create_workspace(base_of(hub), workspace)
    (workspace / "notes.txt").write_text("the work of the agent\n")
    tree = hub.snapshot(workspace, tmp_path / "i", base_of(hub))
    assert "notes.txt" in hub.files(hub.commit(tree, [base_of(hub)], "x"))


@pytest.mark.parametrize("what", ["link", "file"])
def test_replacing_the_directory_of_a_check_file_does_not_block_the_snapshot(tmp_path, user_repo, what):
    """A snapshot that always fails means the run never ends and its work is never saved."""
    (user_repo / "checks").mkdir()
    (user_repo / "checks" / "t.py").write_text("the user's check\n")
    run_git(user_repo, "add", "-A")
    run_git(user_repo, "commit", "-qm", "checks")
    hub = Hub(tmp_path / "hub.git")
    hub.create()
    hub.import_source(user_repo, "main")
    workspace = tmp_path / "ws"
    hub.create_workspace(base_of(hub), workspace)
    (workspace / "work.py").write_text("x = 1\n")
    shutil.rmtree(workspace / "checks")
    if what == "link":
        (workspace / "checks").symlink_to(tmp_path)
    else:
        (workspace / "checks").write_text("not a directory\n")
    tree, _ = hub.final_snapshot(workspace, tmp_path / "i", base_of(hub), ["checks/t.py"])
    commit = hub.commit(tree, [base_of(hub)], "x")
    assert hub.files(commit) == ["README.md", "checks/t.py", "work.py"]  # the check file stays as it was
    assert hub.read_file(commit, "checks/t.py") == "the user's check\n"
