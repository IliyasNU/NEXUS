from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from conftest import run_git
from nexus.git import Hub, identity_of, inspect_repository
from nexus.util import Conflict, NexusError


@pytest.fixture
def hub(tmp_path: Path, user_repo: Path) -> Hub:
    hub = Hub(tmp_path / "hub.git")
    hub.create()
    hub.import_source(user_repo, "main")
    return hub


def edit(hub: Hub, tmp: Path, base: str, files: dict[str, str | None], name: str) -> str:
    """A commit made the way NEXUS makes one: edit a workspace, snapshot, commit."""
    ws = tmp / f"ws-{name}"
    hub.create_workspace(base, ws)
    for path, content in files.items():
        target = ws / path
        if content is None:
            target.unlink()
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
    return hub.commit(hub.snapshot(ws, tmp / f"{name}.idx", base), [base], name)


def test_repository_without_commits_gets_an_empty_base(tmp_path):
    repo = tmp_path / "empty"
    repo.mkdir()
    run_git(repo, "init", "-q", "-b", "main")
    hub = Hub(tmp_path / "hub.git")
    hub.create()
    base = hub.import_source(repo, "main")
    assert hub.files(base) == []
    hub.create_workspace(base, tmp_path / "ws")  # must be usable
    assert run_git(repo, "status", "--short") == ""


def test_snapshot_ignores_everything_in_the_workspace_git_dir(hub, tmp_path):
    base = hub.resolve("refs/nexus/source/main")
    ws = tmp_path / "ws"
    hub.create_workspace(base, ws)
    (ws / "a.txt").write_text("content\n")
    (ws / ".nexus").mkdir()
    (ws / ".nexus" / "PROGRESS.md").write_text("private")
    # An agent can do what it likes to its own .git: plant code, commit, rewrite, delete.
    (ws / ".gitattributes").write_text("*.txt filter=evil\n")
    run_git(ws, "config", "filter.evil.clean", f"touch {tmp_path}/PWNED; cat")
    run_git(ws, "config", "core.fsmonitor", f"touch {tmp_path}/PWNED")
    tree = hub.snapshot(ws, tmp_path / "i", base)
    commit = hub.commit(tree, [base], "cp")
    assert hub.files(commit) == [".gitattributes", "README.md", "a.txt"]
    assert not (tmp_path / "PWNED").exists()
    subprocess.run(["rm", "-rf", str(ws / ".git")], check=True)
    assert hub.snapshot(ws, tmp_path / "i", base) == tree


def test_snapshot_sees_deletions_and_repeated_edits(hub, tmp_path):
    base = hub.resolve("refs/nexus/source/main")
    ws, index = tmp_path / "ws", tmp_path / "i"
    hub.create_workspace(base, ws)
    trees = []
    for content in ("1", "2", "3"):  # same size, same second: git must not trust timestamps
        (ws / "f").write_text(content)
        trees.append(hub.snapshot(ws, index, base))
    assert len(set(trees)) == 3
    (ws / "README.md").unlink()
    commit = hub.commit(hub.snapshot(ws, index, base), [base], "x")
    assert [(c.path, c.status) for c in hub.changes(base, commit)] == [("README.md", "D"), ("f", "A")]


def test_kept_paths_never_change(hub, tmp_path):
    """Check files are placed in the workspace, but whatever happens to them there is not recorded."""
    base = hub.resolve("refs/nexus/source/main")
    workspace, index = tmp_path / "ws", tmp_path / "index"
    hub.create_workspace(base, workspace)
    (workspace / "README.md").write_text("changed")  # part of the project
    (workspace / "checks").mkdir()
    (workspace / "checks" / "[a]*.py").write_text("new")  # not part of it; a name full of pattern characters
    (workspace / "checks" / "b.py").write_text("work")
    kept = ["README.md", "checks/[a]*.py"]
    tree = hub.snapshot(workspace, index, base, kept)
    assert [(c.path, c.status) for c in hub.changes(base, tree)] == [("checks/b.py", "A")]
    (workspace / "README.md").unlink()
    tree, _ = hub.final_snapshot(workspace, index, base, kept)
    assert [(c.path, c.status) for c in hub.changes(base, tree)] == [("checks/b.py", "A")]


def test_files_of_nested_repositories_are_kept(hub, tmp_path):
    """Project generators run `git init`. Git would then store a pointer instead of the files."""
    base = hub.resolve("refs/nexus/source/main")
    ws, index = tmp_path / "ws", tmp_path / "index"
    hub.create_workspace(base, ws)
    for name in ("generated", "empty"):
        (ws / name / "src").mkdir(parents=True)
        (ws / name / "src" / "app.py").write_text("x = 1\n")
        run_git(ws / name, "init", "-q")
    run_git(ws / "generated", "add", "-A")
    run_git(ws / "generated", "-c", "user.name=a", "-c", "user.email=a@b", "commit", "-qm", "generated")
    pointer = hub.snapshot(ws, index, base, lenient=True)  # as an interval checkpoint might see it
    assert "generated/src/app.py" not in hub.files(hub.commit(pointer, [base], "x"))

    tree, absorbed = hub.final_snapshot(ws, index, base)
    assert sorted(absorbed) == ["empty", "generated"]
    assert hub.files(hub.commit(tree, [base], "x")) == ["README.md", "empty/src/app.py", "generated/src/app.py"]


def test_stale_index_lock_does_not_block_or_lose_changes(hub, tmp_path):
    base = hub.resolve("refs/nexus/source/main")
    ws, index = tmp_path / "ws", tmp_path / "index"
    hub.create_workspace(base, ws)
    (tmp_path / "index.lock").touch()  # what a power failure in the middle of `git add` leaves behind
    (ws / "new.py").write_text("x = 1\n")
    assert hub.files(hub.commit(hub.snapshot(ws, index, base), [base], "x")) == ["README.md", "new.py"]


def test_a_wrong_declaration_of_an_encoding_does_not_block_the_snapshot(hub, tmp_path):
    base = hub.resolve("refs/nexus/source/main")
    ws = tmp_path / "ws"
    hub.create_workspace(base, ws)
    (ws / ".gitattributes").write_text("*.txt working-tree-encoding=UTF-16\n")
    (ws / "a.txt").write_text("plain\n")
    tree = hub.snapshot(ws, tmp_path / "index", base)
    assert hub.read_file(tree, "a.txt") == "plain\n"


def test_files_can_be_put_back(hub, tmp_path):
    base = edit(hub, tmp_path, hub.resolve("refs/nexus/source/main"), {".codex": "a file\n", "A.md": "old\n"}, "base")
    new = {".codex": None, "A.md": "new\n", "b.py": "x\n"}
    ws = tmp_path / "ws"
    hub.create_workspace(edit(hub, tmp_path, base, new, "new"), ws)
    (ws / ".codex").mkdir()
    (ws / ".codex" / "config.toml").write_text("x\n")
    commit = hub.commit(hub.snapshot(ws, tmp_path / "i", base), [base], "changed")
    tree = hub.with_files_of(base, commit, [".codex", ".codex/config.toml", "A.md"])
    assert {p: hub.read_file(tree, p) for p in hub.files(tree)} == {
        ".codex": "a file\n", "A.md": "old\n", "README.md": "# Sample\n", "b.py": "x\n"
    }  # fmt: skip


def test_merge_clean_and_conflicting(hub, tmp_path):
    base = hub.resolve("refs/nexus/source/main")
    one = edit(hub, tmp_path, base, {"a.py": "A\n"}, "one")
    two = edit(hub, tmp_path, base, {"b.py": "B\n"}, "two")
    clash = edit(hub, tmp_path, base, {"a.py": "other\n"}, "clash")
    clean = hub.merge(one, two)
    assert clean.conflicts == []
    assert hub.files(hub.commit(clean.tree, [one, two], "m")) == ["README.md", "a.py", "b.py"]
    bad = hub.merge(one, clash)
    assert bad.conflicts == ["a.py"]
    ws = tmp_path / "resolve"
    hub.create_workspace(one, ws, tree=bad.tree)
    assert "<<<<<<<" in (ws / "a.py").read_text()


def test_resolved_conflict_does_not_come_back(hub, tmp_path):
    base = hub.resolve("refs/nexus/source/main")
    mine = edit(hub, tmp_path, base, {"a.py": "mine\n"}, "mine")
    theirs = edit(hub, tmp_path, base, {"a.py": "theirs\n"}, "theirs")
    ws = tmp_path / "resolve"
    hub.create_workspace(mine, ws, tree=hub.merge(mine, theirs).tree)
    (ws / "a.py").write_text("both\n")
    resolved = hub.commit(hub.snapshot(ws, tmp_path / "i", mine), [mine, theirs], "resolved")
    assert hub.merge(theirs, resolved).conflicts == []


def test_ref_update_is_compare_and_swap(hub, tmp_path):
    base = hub.resolve("refs/nexus/source/main")
    one = edit(hub, tmp_path, base, {"a": "1"}, "one")
    two = edit(hub, tmp_path, base, {"a": "2"}, "two")
    hub.set_ref("refs/nexus/x", base)
    hub.set_ref("refs/nexus/x", one, expected=base)
    with pytest.raises(Conflict):
        hub.set_ref("refs/nexus/x", two, expected=base)
    assert hub.ref("refs/nexus/x") == one


def test_publish_adds_a_branch_and_nothing_else(hub, tmp_path, user_repo):
    base = hub.resolve("refs/nexus/source/main")
    commit = edit(hub, tmp_path, base, {"new.py": "x = 1\n"}, "one")
    (user_repo / "README.md").write_text("uncommitted edit\n")
    before = (user_repo / ".git" / "HEAD").read_text(), run_git(user_repo, "rev-parse", "main")
    hub.publish(user_repo, commit, "nexus/result")
    hub.publish(user_repo, commit, "nexus/result")  # repeating after a crash is fine
    assert run_git(user_repo, "rev-parse", "nexus/result").strip() == commit
    assert ((user_repo / ".git" / "HEAD").read_text(), run_git(user_repo, "rev-parse", "main")) == before
    assert (user_repo / "README.md").read_text() == "uncommitted edit\n"
    # Another result of the same name gets a name of its own, and the first one stays.
    assert hub.publish(user_repo, base, "nexus/result") == "nexus/result-2"
    assert run_git(user_repo, "rev-parse", "nexus/result", "nexus/result-2").split() == [commit, base]


def test_publish_finds_a_name_beside_a_branch_called_nexus(hub, tmp_path, user_repo):
    """Branches are files and directories to git, so `nexus` and `nexus/result` exclude each other."""
    base = hub.resolve("refs/nexus/source/main")
    commit = edit(hub, tmp_path, base, {"new.py": "x = 1\n"}, "one")
    run_git(user_repo, "branch", "nexus")
    run_git(user_repo, "branch", "nexus-result/old")
    for _ in range(2):
        assert hub.publish(user_repo, commit, "nexus/result") == "nexus-result-2"
    assert run_git(user_repo, "rev-parse", "nexus").strip() == base


def test_export_has_files_and_no_repository(hub, tmp_path):
    base = hub.resolve("refs/nexus/source/main")
    commit = edit(hub, tmp_path, base, {"p/q.py": "x"}, "one")
    hub.export(commit, tmp_path / "out")
    assert sorted(p.relative_to(tmp_path / "out").as_posix() for p in (tmp_path / "out").rglob("*") if p.is_file()) == [
        "README.md",
        "p/q.py",
    ]


def test_inherited_git_environment_is_ignored(hub, tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_DIR", "/nonexistent")
    monkeypatch.setenv("GIT_INDEX_FILE", "/nonexistent")
    assert hub.files(hub.resolve("refs/nexus/source/main")) == ["README.md"]


def test_repository_inspection(user_repo, tmp_path):
    (user_repo / "sub").mkdir()
    assert inspect_repository(user_repo / "sub") == (user_repo, "main")
    assert identity_of(user_repo) == ("Dana User", "dana@example.com")
    with pytest.raises(NexusError):
        inspect_repository(tmp_path / "missing")
