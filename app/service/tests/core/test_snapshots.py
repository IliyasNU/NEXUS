"""С5 on real folders. Next to every project lie files of somebody else, which nothing may touch."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from nexus2.core.snapshots import NoSnapshot, Snapshots


@pytest.fixture
def place(tmp_path):
    root = Path(os.path.realpath(tmp_path)) / "Мои проекты" / "тест 1"
    root.mkdir(parents=True)
    (root.parent / "чужое").mkdir()
    (root.parent / "чужое" / "важно.txt").write_text("не трогать", "utf-8")
    yield root
    assert (root.parent / "чужое" / "важно.txt").read_text("utf-8") == "не трогать"


def content(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def undo(snapshots: Snapshots, root: Path, before: str, after: str, keep: set[str] | None = None):
    entries = snapshots.entries("p", root, before, after)
    return snapshots.conflicts(root, entries), lambda: snapshots.restore("p", root, entries, keep or set())


def test_everything_comes_back_without_git_in_the_project(place, tmp_path):
    (place / "src").mkdir()
    files = {
        "a.txt": "раз\r\nдва\r\n".encode(), "src/старый файл.py": b"print(1)\n", ".env": b"SECRET=1", "bin.dat": bytes(range(256)),
        "пустой": b"", ".gitignore": b".env\n", ".gitattributes": b"* text=auto eol=lf\n*.dat filter=lfs\n",
    }  # fmt: skip
    for name, data in files.items():
        (place / name).write_bytes(data)
    snapshots = Snapshots(tmp_path / "отмена")
    before = snapshots.take("p", place, "t/before")
    (place / "a.txt").write_bytes(b"changed")
    (place / ".env").unlink()
    (place / "src" / "старый файл.py").rename(place / "src" / "новое имя.py")
    (place / "new" / "deep").mkdir(parents=True)
    (place / "new" / "deep" / "x.txt").write_bytes(b"x")
    (place / "bin.dat").write_bytes(b"\0\1")
    after = snapshots.take("p", place, "t/after")

    shown = {f["path"]: f for f in snapshots.changes("p", place, before, after)}
    assert {(p, f["status"]) for p, f in shown.items()} == {
        ("a.txt", "modified"), (".env", "deleted"), ("src/новое имя.py", "renamed"), ("new/deep/x.txt", "added"), ("bin.dat", "modified"),
    }  # fmt: skip
    assert shown["src/новое имя.py"]["old_path"] == "src/старый файл.py"
    assert shown["bin.dat"]["binary"] and not shown["a.txt"]["binary"]
    assert (shown["a.txt"]["added"], shown["a.txt"]["deleted"]) == (1, 2)

    conflicts, restore = undo(snapshots, place, before, after)
    assert conflicts == []
    done, left = restore()
    assert left == [] and len(done) == 6
    assert content(place) == files and not (place / "new").exists()
    assert not (place / ".git").exists()


def test_the_repository_of_the_user_is_not_touched(place, tmp_path):
    def git(*arguments: str) -> str:
        return subprocess.run(
            ["git", *arguments], cwd=place, check=True, capture_output=True, text=True, encoding="utf-8"
        ).stdout

    git("init", "-q")
    git("config", "user.email", "a@example.com")
    git("config", "user.name", "a")
    (place / "a.txt").write_text("1")
    (place / "b.txt").write_text("1")
    git("add", ".")
    git("commit", "-qm", "1")
    (place / "a.txt").write_text("stashed")
    git("stash")
    (place / "a.txt").write_text("staged")
    git("add", "a.txt")
    (place / "a.txt").write_text("not staged")
    repository = content(place / ".git")
    snapshots = Snapshots(tmp_path / "undo")
    before = snapshots.take("p", place, "t/before")
    (place / "a.txt").write_text("agent")
    after = snapshots.take("p", place, "t/after")
    undo(snapshots, place, before, after)[1]()
    assert content(place / ".git") == repository
    assert (place / "a.txt").read_text() == "not staged"
    assert git("status", "--porcelain") == "MM a.txt\n" and git("stash", "list").count("\n") == 1


def test_later_work_of_the_user_is_kept(place, tmp_path):
    for name in ("a.txt", "b.txt", "c.txt"):
        (place / name).write_text("old")
    snapshots = Snapshots(tmp_path / "undo")
    before = snapshots.take("p", place, "t/before")
    (place / "a.txt").write_text("agent")
    (place / "b.txt").write_text("agent")
    (place / "c.txt").unlink()
    (place / "new.txt").write_text("agent")
    after = snapshots.take("p", place, "t/after")
    (place / "a.txt").write_text("user")
    (place / "c.txt").write_text("user")
    (place / "new.txt").write_text("user")
    conflicts, restore = undo(snapshots, place, before, after, {"a.txt", "c.txt", "new.txt"})
    assert sorted(conflicts) == ["a.txt", "c.txt", "new.txt"]
    assert restore() == (["b.txt"], ["a.txt", "c.txt", "new.txt"])
    assert {k: v.decode() for k, v in content(place).items()} == {
        "a.txt": "user",
        "b.txt": "old",
        "c.txt": "user",
        "new.txt": "user",
    }


def test_no_way_out_through_a_link(place, tmp_path):
    """The agent replaces a folder with a link to somebody else's. Undo must not write or delete behind it."""
    (place / "src").mkdir()
    (place / "src" / "важно.txt").write_text("мой", "utf-8")
    snapshots = Snapshots(tmp_path / "undo")
    before = snapshots.take("p", place, "t/before")
    (place / "src" / "важно.txt").unlink()
    (place / "src").rmdir()
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(place / "src"), str(place.parent / "чужое")], check=True, capture_output=True
    )
    after = snapshots.take("p", place, "t/after")
    conflicts, _ = undo(snapshots, place, before, after)
    assert conflicts == ["src/важно.txt"]


def test_what_is_left_out(place, tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=place, check=True)
    for folder in ("node_modules", "src/.venv", "src/build", "bin"):
        (place / folder).mkdir(parents=True)
        (place / folder / "x").write_text("1")
    subprocess.run(["git", "add", "-f", "bin/x"], cwd=place, check=True)  # a folder of sources, whatever its name says
    (place / "build.py").write_text("1")
    (place / "big").write_bytes(b"\0" * (50 * 1024 * 1024 + 1))
    snapshots = Snapshots(tmp_path / "undo")
    tree = snapshots.take("p", place, "t/before")
    assert snapshots._git("p", place, "ls-tree", "-r", "--name-only", tree).decode().split() == ["bin/x", "build.py"]


def test_only_this_user_can_open_the_store(place, tmp_path):
    snapshots = Snapshots(tmp_path / "undo")
    snapshots.take("p", place, "t/before")
    rights = subprocess.run(
        ["icacls", str(tmp_path / "undo" / "p.git")], capture_output=True, check=True
    ).stdout.decode("cp866")
    assert rights.count("(F)") == 2 and "BUILTIN" not in rights


def test_a_locked_file_does_not_stop_the_snapshot_and_old_ones_go(place, tmp_path):
    import win32con
    import win32file

    (place / "a.txt").write_text("1")
    (place / "locked.txt").write_text("1")
    handle = win32file.CreateFile(
        str(place / "locked.txt"), win32con.GENERIC_READ, 0, None, win32con.OPEN_EXISTING, 0, None
    )
    snapshots = Snapshots(tmp_path / "undo")
    tree = snapshots.take("p", place, "old/before")
    win32file.CloseHandle(handle)
    assert snapshots._git("p", place, "ls-tree", "-r", "--name-only", tree).decode().split() == ["a.txt"]
    (place / "a.txt").write_text("2")
    kept = snapshots.take("p", place, "new/before")
    snapshots.take("gone", place, "x/before")
    snapshots.forget({"p": {"new/before"}})
    assert snapshots._git("p", place, "ls-tree", "-r", "--name-only", kept)
    with pytest.raises(subprocess.CalledProcessError):
        snapshots._git("p", place, "ls-tree", tree)
    assert not (tmp_path / "undo" / "gone.git").exists()


def test_the_reason_is_told(place, tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", "")
    with pytest.raises(NoSnapshot, match="Git"):
        Snapshots(tmp_path / "undo").take("p", place, "t/before")
