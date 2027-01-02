"""The files of a project before and after every turn, and the way back (С5).

Everything lies in a git store of our own with an index of our own, in the folder of NEXUS. The project is only read,
until the user asks for an undo: its repository, index, stash and branches are never touched, and it needs none. Only bytes
are kept, no line ends are changed and no filters run, whatever the project has in `.gitattributes`.

The store also has files that git ignores, such as `.env`. So nobody but this user may open it.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import stat
import subprocess
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..host.paths import final, inside

log = logging.getLogger("nexus2")
DAYS = 30
TOO_BIG = 50 * 1024 * 1024
TOO_MANY = 200_000
DIFF_LIMIT = 200_000
LEFT_OUT = frozenset(
    "node_modules .venv venv __pycache__ .pytest_cache .mypy_cache .ruff_cache .tox .nox .gradle .next .nuxt .turbo "
    ".parcel-cache .git .hg .svn".split()
)
"""Folders that can be made again, and repositories. A file with such a name is kept."""
OFTEN_BUILT = frozenset("dist build out target bin obj coverage".split())
"""In a repository these are left out, unless it has files in them: then they are not the output of a build."""
ADD = ("-c", "core.bigFileThreshold=1", "update-index", "-z", "--add", "--replace", "--stdin")
"""The threshold puts new files into one pack. As files of their own they take three times as long on Windows."""
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


class NoSnapshot(Exception):
    """With a reason for the user."""


@dataclass(frozen=True)
class Entry:
    path: str
    before: str | None
    after: str | None


class Snapshots:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.locks: dict[str, threading.Lock] = {}

    # -- taking ------------------------------------------------------------------------------

    def take(self, project_id: str, root: Path, name: str) -> str:
        """The tree of all files as they are now. Unchanged files are not read again."""
        with self._lock(project_id):
            self._prepare(project_id)
            found = set(_walk(root, self._built(root)))
            known = set(_split(self._git(project_id, root, "ls-files", "-z")))
            if gone := known - found:
                self._git(project_id, root, "update-index", "-z", "--force-remove", "--stdin", input=_join(gone))
            self._add(project_id, root, found)
            tree = self._git(project_id, root, "write-tree").decode().strip()
            if tree != EMPTY_TREE:
                self._git(project_id, root, "update-ref", f"refs/nexus/{name}", tree)
            return tree

    def _built(self, root: Path) -> set[str] | None:
        """Folders with names from OFTEN_BUILT that the user has files in. None without a repository: then all are kept."""
        if not (root / ".git").exists():
            return None
        asked = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "-C", str(root), "ls-files", "-z"], capture_output=True, check=False,
            env=_environment(), creationflags=subprocess.CREATE_NO_WINDOW,
        )  # fmt: skip
        kept: set[str] = set()
        for path in _split(asked.stdout):
            parts = path.split("/")[:-1]
            kept |= {"/".join(parts[: i + 1]) for i, part in enumerate(parts) if part.lower() in OFTEN_BUILT}
        return kept

    def _add(self, project_id: str, root: Path, paths: set[str]) -> None:
        try:
            self._git(project_id, root, *ADD, input=_join(paths))
        except subprocess.CalledProcessError:
            # One file that is locked must not cost the whole snapshot.
            for path in sorted(paths):
                try:
                    with (root / path).open("rb"):
                        pass
                except OSError:
                    paths = paths - {path}
                    log.warning("a file could not be read for the snapshot")
            self._git(project_id, root, *ADD, input=_join(paths))

    def _prepare(self, project_id: str) -> None:
        store = self.folder / f"{project_id}.git"
        if (store / "HEAD").exists():
            return
        if not shutil.which("git"):
            raise NoSnapshot("Git не установлен, поэтому отменить изменения будет нельзя.")
        self.folder.mkdir(parents=True, exist_ok=True)
        _only_for_this_user(self.folder)
        subprocess.run(
            ["git", "init", "-q", "--bare", "--template=", str(store)], check=True, capture_output=True,
            env=_environment(), creationflags=subprocess.CREATE_NO_WINDOW,
        )  # fmt: skip
        (store / "info").mkdir(exist_ok=True)
        (store / "info" / "attributes").write_text(
            "* -text !eol !filter -ident !working-tree-encoding !diff\n", "utf-8"
        )

    def _git(self, project_id: str, root: Path, *arguments: str, input: bytes | None = None) -> bytes:
        store = self.folder / f"{project_id}.git"
        command = [
            "git", f"--git-dir={store}", f"--work-tree={root}", "-c", "core.autocrlf=false", "-c", "core.safecrlf=false",
            "-c", "core.longpaths=true", "-c", "core.fsmonitor=false", "-c", "core.symlinks=false",
            "-c", "core.quotepath=false", "-c", "core.filemode=false", "-c", "gc.auto=0", "-c", "core.protectNTFS=false", *arguments,
        ]  # fmt: skip
        try:
            done = subprocess.run(
                command, cwd=root, input=input, capture_output=True, check=True,
                env=_environment() | {"GIT_INDEX_FILE": str(self.folder / f"{project_id}.index")},
                creationflags=subprocess.CREATE_NO_WINDOW,
            )  # fmt: skip
        except FileNotFoundError as error:
            raise NoSnapshot("Git не найден, поэтому отменить изменения нельзя.") from error
        return done.stdout

    def _lock(self, project_id: str) -> threading.Lock:
        return self.locks.setdefault(project_id, threading.Lock())

    # -- comparing ---------------------------------------------------------------------------

    def entries(self, project_id: str, root: Path, before: str, after: str) -> list[Entry]:
        parts = _split(self._git(project_id, root, "diff-tree", "-r", "-z", "--no-renames", before, after))
        found = []
        for head, path in zip(parts[::2], parts[1::2], strict=True):
            _, _, old, new, _ = head.split(" ")
            found.append(Entry(path, None if set(old) == {"0"} else old, None if set(new) == {"0"} else new))
        return found

    def changes(self, project_id: str, root: Path, before: str, after: str) -> list[dict[str, Any]]:
        """As the window shows them, with renames."""
        names = _split(self._git(project_id, root, "diff-tree", "-r", "-z", "-M", "--name-status", before, after))
        files: list[dict[str, Any]] = []
        position = 0
        while position < len(names):
            status = names[position][0]
            renamed = status in "RC"
            paths = names[position + 1 : position + (3 if renamed else 2)]
            position += 1 + len(paths)
            files.append({
                "path": paths[-1], "old_path": paths[0] if renamed else None,
                "status": {"A": "added", "D": "deleted", "R": "renamed", "C": "added"}.get(status, "modified"),
            })  # fmt: skip
        for file in files:
            only = [file["path"], *([file["old_path"]] if file["old_path"] else [])]
            literal = [f":(literal){path}" for path in only]
            text = self._git(project_id, root, "diff-tree", "-r", "-M", "-p", "--no-color", "--no-ext-diff", before, after,
                             "--", *literal).decode("utf-8", "replace")  # fmt: skip
            body = text[text.index("\n@@") + 1 :] if "\n@@" in text else ""
            lines = body.splitlines()
            file |= {
                "binary": "\nBinary files " in text or "\nGIT binary patch" in text,
                "added": sum(line.startswith("+") for line in lines),
                "deleted": sum(line.startswith("-") for line in lines),
                "diff": body[:DIFF_LIMIT],
                "cut": len(body) > DIFF_LIMIT,
            }
        return files

    # -- going back --------------------------------------------------------------------------

    def conflicts(self, root: Path, entries: list[Entry]) -> list[str]:
        """Files that are no longer as the turn has left them. Somebody has worked on them since."""
        found = []
        for entry in entries:
            now = _blob(root, entry.path)
            if now not in (entry.after, entry.before):
                found.append(entry.path)
        return found

    def restore(self, project_id: str, root: Path, entries: list[Entry], keep: set[str]) -> tuple[list[str], list[str]]:
        """Paths that are back, and those that stay because of `keep` or because Windows does not let go of them."""
        done, left = [], sorted(keep)
        with self._lock(project_id):
            for entry in entries:
                if entry.path in keep:
                    continue
                if _blob(root, entry.path) == entry.before:  # after an undo that was interrupted
                    done.append(entry.path)
                    continue
                content = self._git(project_id, root, "cat-file", "blob", entry.before) if entry.before else None
                try:
                    _put(root, entry.path, content)
                    done.append(entry.path)
                except OSError:
                    log.exception("a file could not be restored")
                    left.append(entry.path)
        return done, left

    # -- forgetting --------------------------------------------------------------------------

    def forget(self, alive: dict[str, set[str]]) -> None:
        """Keep only these names, per project. What nothing refers to any more is deleted for good."""
        for store in self.folder.glob("*.git"):
            project_id = store.stem
            with self._lock(project_id):
                try:
                    if project_id not in alive:
                        _remove_tree(store)
                        (self.folder / f"{project_id}.index").unlink(missing_ok=True)
                        continue
                    refs = (
                        self._git(project_id, store, "for-each-ref", "--format=%(refname)", "refs/nexus")
                        .decode()
                        .split()
                    )
                    old = [ref for ref in refs if ref.removeprefix("refs/nexus/") not in alive[project_id]]
                    if old:
                        self._git(
                            project_id,
                            store,
                            "update-ref",
                            "--stdin",
                            input="".join(f"delete {r}\n" for r in old).encode(),
                        )
                        self._git(project_id, store, "gc", "-q", "--prune=now")
                except (OSError, subprocess.CalledProcessError, NoSnapshot):
                    log.exception("old snapshots could not be removed")


def _walk(root: Path, sources: set[str] | None) -> Iterator[str]:
    """Files below `root`, with `/`. Links and junctions are not followed: behind them is another place."""
    count = 0
    folders = [(str(root), "")]
    while folders:
        folder, prefix = folders.pop()
        try:
            content = list(os.scandir(folder))
        except OSError:
            continue
        for item in content:
            try:
                info = item.stat(follow_symlinks=False)
            except OSError:
                continue
            if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT and info.st_reparse_tag in (
                stat.IO_REPARSE_TAG_SYMLINK, stat.IO_REPARSE_TAG_MOUNT_POINT,
            ):  # fmt: skip
                continue
            if stat.S_ISDIR(info.st_mode):
                name = item.name.lower()
                built = sources is not None and name in OFTEN_BUILT and prefix + item.name not in sources
                if name not in LEFT_OUT and not built:
                    folders.append((item.path, f"{prefix}{item.name}/"))
            elif info.st_size <= TOO_BIG and item.name != ".git":
                count += 1
                if count > TOO_MANY:
                    raise NoSnapshot(f"В проекте больше {TOO_MANY} файлов, поэтому отменить изменения будет нельзя.")
                yield prefix + item.name


def _blob(root: Path, path: str) -> str | None:
    """The name git would give to the file as it is now. None if there is none."""
    file = root / path
    if not _reachable(root, path):
        return "elsewhere"
    try:
        content = file.read_bytes()
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError:  # a folder in its place, or locked
        return "unreadable"
    return hashlib.sha1(b"blob %d\0" % len(content) + content, usedforsecurity=False).hexdigest()


def _reachable(root: Path, path: str) -> bool:
    """Not through a link that was put there since."""
    real = final(str(root / path), str(root))
    return (
        bool(real)
        and inside(real or "", str(root))
        and os.path.normcase(real or "") == os.path.normcase(str(root / path))
    )


def _put(root: Path, path: str, content: bytes | None) -> None:
    file = root / path
    for attempt in range(20):  # an editor or a virus scanner may hold the file for a moment
        try:
            if content is None:
                file.unlink(missing_ok=True)
                _remove_empty(root, file.parent)
            else:
                file.parent.mkdir(parents=True, exist_ok=True)
                beside = file.with_name(f".{file.name[:80]}.nexus-undo")
                beside.write_bytes(content)
                try:
                    os.replace(beside, file)
                finally:
                    beside.unlink(missing_ok=True)
            return
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.05)


def _remove_empty(root: Path, folder: Path) -> None:
    while folder != root and inside(str(folder), str(root)):
        try:
            folder.rmdir()
        except OSError:
            return
        folder = folder.parent


def _remove_tree(folder: Path) -> None:
    def writable(function: Any, path: str, _: BaseException) -> None:  # git makes its objects read-only
        os.chmod(path, stat.S_IWRITE)
        function(path)

    shutil.rmtree(folder, onexc=writable)


def _only_for_this_user(folder: Path) -> None:
    import win32api
    import win32con
    import win32security

    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    user = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
    access = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
        f"D:P(A;OICI;FA;;;{win32security.ConvertSidToStringSid(user)})(A;OICI;FA;;;SY)", win32security.SDDL_REVISION_1
    ).GetSecurityDescriptorDacl()
    win32security.SetNamedSecurityInfo(
        str(folder), win32security.SE_FILE_OBJECT,
        win32security.DACL_SECURITY_INFORMATION | win32security.PROTECTED_DACL_SECURITY_INFORMATION, None, None, access, None,
    )  # fmt: skip


def _environment() -> dict[str, str]:
    """No settings of the user or the machine, and none that a surrounding git has left."""
    env = {name: value for name, value in os.environ.items() if not name.upper().startswith("GIT_")}
    return env | {
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "LC_ALL": "C",
    }


def _join(paths: set[str]) -> bytes:
    return b"".join(path.encode("utf-8", "surrogatepass") + b"\0" for path in sorted(paths))


def _split(output: bytes) -> list[str]:
    return [part.decode("utf-8", "surrogateescape") for part in output.split(b"\0") if part]
