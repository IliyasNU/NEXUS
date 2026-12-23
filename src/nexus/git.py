"""Git plumbing around the hub, a private bare repository per project (ADR 0004).

Workspaces belong to agents and are not trusted: their `.git` is never read. Snapshots go
straight from the working tree into the hub, using the hub's config and a private index.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .util import Conflict, NexusError

EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
PRIVATE_DIR = ".nexus"
NEXUS_IDENTITY = ("NEXUS", "nexus@localhost")


class GitError(NexusError):
    pass


def _env(**extra: str) -> dict[str, str]:
    # Inherited GIT_* variables could redirect commands to another repository.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0", LC_ALL="C.UTF-8")
    env.update(extra)
    return env


def git(*args: str, cwd: Path | None = None, ok: tuple[int, ...] = (0,), data: bytes | None = None, **env: str) -> str:
    result = subprocess.run(
        ["git", "-c", "core.quotepath=off", *args], cwd=cwd, env=_env(**env), input=data, capture_output=True, check=False
    )
    if result.returncode not in ok:
        message = result.stderr.decode(errors="replace").strip()
        raise GitError(f"git {args[0] if args[0] != '-c' else args[2]} failed: {message}")
    return result.stdout.decode(errors="replace")


@dataclass
class Merge:
    tree: str
    conflicts: list[str] = field(default_factory=list)


@dataclass
class Change:
    path: str
    status: str
    added: int
    deleted: int


class Hub:
    def __init__(self, path: Path) -> None:
        self.path = path

    def _git(self, *args: str, ok: tuple[int, ...] = (0,), data: bytes | None = None, **env: str) -> str:
        return git(*args, ok=ok, data=data, GIT_DIR=str(self.path), **env)

    # -- project setup ---------------------------------------------------------------------

    def create(self) -> None:
        if not (self.path / "HEAD").exists():
            git("init", "-q", "--bare", str(self.path))
        self._git("config", "gc.auto", "0")  # checkpoints must not disappear behind our back
        exclude = self.path / "info" / "exclude"
        exclude.parent.mkdir(exist_ok=True)
        exclude.write_text(f"/{PRIVATE_DIR}/\n", encoding="utf-8")

    def import_source(self, repo: Path, branch: str) -> str:
        """Fetch the user's branch (read-only for their repository) and return its commit."""
        if git("rev-parse", "--verify", "-q", f"refs/heads/{branch}", cwd=repo, ok=(0, 1)).strip():
            self._git("fetch", "-q", "--no-tags", str(repo), f"+refs/heads/{branch}:refs/nexus/source/{branch}")
            return self.resolve(f"refs/nexus/source/{branch}")
        # A repository without commits: start from an empty root commit.
        root = self.commit(EMPTY_TREE, [], "Start of project", when="1970-01-01T00:00:00Z")
        self.set_ref(f"refs/nexus/source/{branch}", root)
        return root

    # -- objects and refs ------------------------------------------------------------------

    def resolve(self, revision: str) -> str:
        return self._git("rev-parse", "--verify", f"{revision}^{{commit}}").strip()

    def tree_of(self, commit: str) -> str:
        return self._git("rev-parse", "--verify", f"{commit}^{{tree}}").strip()

    def commit(
        self,
        tree: str,
        parents: list[str],
        message: str,
        identity: tuple[str, str] = NEXUS_IDENTITY,
        when: str | None = None,
    ) -> str:
        if tree == EMPTY_TREE:
            self._git("hash-object", "-w", "-t", "tree", "--stdin", data=b"")
        env = {
            "GIT_AUTHOR_NAME": identity[0],
            "GIT_AUTHOR_EMAIL": identity[1],
            "GIT_COMMITTER_NAME": identity[0],
            "GIT_COMMITTER_EMAIL": identity[1],
        }
        if when:
            env.update(GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)
        flags = [flag for parent in parents for flag in ("-p", parent)]
        return self._git("commit-tree", tree, *flags, "-F", "-", data=message.encode(), **env).strip()

    def set_ref(self, ref: str, commit: str, expected: str | None = None) -> None:
        """Point `ref` at `commit`. With `expected`, only if the ref still has that value."""
        try:
            self._git("update-ref", ref, commit, *([expected] if expected else []))
        except GitError as error:
            raise Conflict(f"{ref} moved: {error}") from error

    def ref(self, name: str) -> str | None:
        return self._git("rev-parse", "--verify", "-q", name, ok=(0, 1)).strip() or None

    def is_ancestor(self, old: str, new: str) -> bool:
        result = subprocess.run(
            ["git", "merge-base", "--is-ancestor", old, new], env=_env(GIT_DIR=str(self.path)), capture_output=True, check=False
        )
        return result.returncode == 0

    # -- workspaces ------------------------------------------------------------------------

    def create_workspace(self, commit: str, dest: Path, tree: str | None = None) -> None:
        """Build a new, independent working copy of `commit`.

        `tree` replaces the file content, which is how a merge with conflict markers is handed
        to an agent. Any leftover directory from an interrupted attempt is discarded.
        """
        if dest.exists():
            shutil.rmtree(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        git("clone", "-q", "--local", "--no-checkout", "--no-tags", str(self.path), str(dest))
        git("checkout", "-q", "-B", "work", commit, cwd=dest)
        git("remote", "remove", "origin", cwd=dest)
        # Agents may commit locally. It has no effect on NEXUS, but it should not fail.
        git("config", "user.name", "NEXUS workspace", cwd=dest)
        git("config", "user.email", "workspace@localhost", cwd=dest)
        (dest / ".git" / "info" / "exclude").write_text(f"/{PRIVATE_DIR}/\n", encoding="utf-8")
        if tree and tree != self.tree_of(commit):
            git("read-tree", "-m", "-u", commit, tree, cwd=dest)
            git("reset", "-q", cwd=dest)

    def export(self, commit: str, dest: Path) -> None:
        """Write the files of `commit` without any repository, for verification."""
        if dest.exists():
            shutil.rmtree(dest)
        dest.mkdir(parents=True)
        index = dest.parent / f".{dest.name}.index"
        env = {"GIT_INDEX_FILE": str(index), "GIT_WORK_TREE": str(dest)}
        try:
            self._git("read-tree", commit, **env)
            self._git("checkout-index", "-a", "-q", f"--prefix={dest}/", **env)
        finally:
            index.unlink(missing_ok=True)

    def snapshot(self, workspace: Path, index: Path, start: str) -> str:
        """Store the current files of `workspace` in the hub and return the tree id."""
        env = {"GIT_WORK_TREE": str(workspace), "GIT_INDEX_FILE": str(index)}
        if not index.exists():
            self._git("read-tree", start, **env)
        git("add", "-A", ".", cwd=workspace, GIT_DIR=str(self.path), **env)
        return self._git("write-tree", **env).strip()

    # -- comparing and merging -------------------------------------------------------------

    def merge(self, ours: str, theirs: str) -> Merge:
        """Three-way merge without a checkout. With conflicts, the tree contains the markers."""
        out = self._git("merge-tree", "--write-tree", "--name-only", "--no-messages", "-z", ours, theirs, ok=(0, 1))
        tree, *conflicts = [part for part in out.split("\0") if part]
        return Merge(tree, conflicts)

    def changes(self, old: str, new: str) -> list[Change]:
        stats: dict[str, tuple[int, int]] = {}
        for record in self._git("diff", "--numstat", "--no-renames", "-z", old, new).split("\0"):
            if record:
                added, deleted, path = record.split("\t", 2)
                stats[path] = (0 if added == "-" else int(added), 0 if deleted == "-" else int(deleted))
        parts = [p for p in self._git("diff", "--name-status", "--no-renames", "-z", old, new).split("\0") if p]
        return [Change(path, status[0], *stats.get(path, (0, 0))) for status, path in zip(parts[::2], parts[1::2], strict=True)]

    def diff(self, old: str, new: str, path: str | None = None) -> str:
        return self._git("diff", "--no-color", "--no-ext-diff", "--no-textconv", old, new, *(["--", path] if path else []))

    def files(self, commit: str) -> list[str]:
        return [p for p in self._git("ls-tree", "-r", "--name-only", "-z", commit).split("\0") if p]

    def embedded_repos(self, commit: str) -> list[str]:
        """Paths recorded as nested repositories: their content is NOT part of the snapshot."""
        entries = self._git("ls-tree", "-r", "-z", commit).split("\0")
        return [entry.split("\t", 1)[1] for entry in entries if entry.startswith("160000 ")]

    def read_file(self, commit: str, path: str) -> str:
        return self._git("cat-file", "blob", f"{commit}:{path}")

    # -- the user's repository -------------------------------------------------------------

    def publish(self, repo: Path, commit: str, branch: str) -> None:
        """Add `branch` to the user's repository. Never moves an existing branch or the checkout."""
        ref = f"refs/heads/{branch}"
        present = git("rev-parse", "--verify", "-q", ref, cwd=repo, ok=(0, 1)).strip()
        if present == commit:
            return
        if present:
            raise Conflict(f"Branch {branch} already exists in {repo} with other content")
        self.set_ref("refs/nexus/publish", commit)
        git("fetch", "-q", "--no-tags", "--no-write-fetch-head", str(self.path), f"refs/nexus/publish:{ref}", cwd=repo)


def inspect_repository(path: Path) -> tuple[Path, str]:
    """Return the top level and current branch of a user's repository."""
    if not path.is_dir():
        raise NexusError(f"{path} is not a directory")
    try:
        top = Path(git("rev-parse", "--show-toplevel", cwd=path).strip())
        branch = git("symbolic-ref", "--short", "-q", "HEAD", cwd=path, ok=(0, 1)).strip()
    except GitError as error:
        raise NexusError(f"{path} is not a usable git repository: {error}") from error
    if not branch:
        raise NexusError(f"{path} has a detached HEAD. Check out a branch or name one explicitly.")
    return top, branch


def identity_of(repo: Path) -> tuple[str, str]:
    """The identity the user commits with in this repository, or a neutral one."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}

    def value(key: str) -> str:
        result = subprocess.run(["git", "config", key], cwd=repo, env=env, capture_output=True, text=True, check=False)
        return result.stdout.strip()

    name, email = value("user.name"), value("user.email")
    return (name, email) if name and email else NEXUS_IDENTITY
