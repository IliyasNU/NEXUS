"""Git plumbing around the hub, a private bare repository per project (ADR 0004).

Workspaces belong to agents and are not trusted: their `.git` is never read. Snapshots go
straight from the working tree into the hub, using the hub's config and a private index.
"""

from __future__ import annotations

import itertools
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Collection, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from .util import Conflict, NexusError, clip

EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
LOOSE = 5000
PRIVATE_DIR = ".nexus"
# Never part of a snapshot unless the project tracks it or its .gitignore says otherwise (`!node_modules/`).
EXCLUDED = [
    f"/{PRIVATE_DIR}", "__pycache__/", "*.pyc", "node_modules/", ".venv/", ".pytest_cache/", ".mypy_cache/",
    ".ruff_cache/", ".DS_Store",
]  # fmt: skip
NEXUS_IDENTITY = ("NEXUS", "nexus@localhost")
# Two of these have defaults in the home directory, which apply even without a global config. The last one writes
# the files of a workspace with all processors: a third of the time for 60,000 files.
_SET = ("core.quotepath=off", "core.excludesFile=/dev/null", "core.attributesFile=/dev/null", "checkout.workers=0")
SETTINGS = [part for setting in _SET for part in ("-c", setting)]


class GitError(NexusError):
    pass


def _env(extra: dict[str, str] | None = None) -> dict[str, str]:
    # Inherited GIT_* variables could redirect commands to another repository.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0", LC_ALL="C.UTF-8")
    env.update(extra or {})
    return env


def git(
    *args: str,
    cwd: Path | None = None,
    ok: tuple[int, ...] = (0,),
    data: bytes | None = None,
    env: dict[str, str] | None = None,
) -> str:
    if cwd and not cwd.is_dir():  # a repository that was moved
        raise NexusError("{path} is not a directory", path=cwd)
    result = subprocess.run(
        ["git", *SETTINGS, *args],
        cwd=cwd,
        env=_env(env),
        input=data,
        capture_output=True,
        check=False,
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


ESCAPES = {"a": "\a", "b": "\b", "t": "\t", "n": "\n", "v": "\v", "f": "\f", "r": "\r"}


def _path_in(header: str) -> str:
    """The path in `diff --git a/x b/x`. Both halves are equal, which settles where a name with spaces ends."""
    names = header.removeprefix("diff --git ")
    first = names[: len(names) // 2]
    if not first.startswith('"'):
        return first[2:]
    return re.sub(
        r"\\([0-7]{3}|.)", lambda m: chr(int(m[1], 8)) if len(m[1]) == 3 else ESCAPES.get(m[1], m[1]), first[3:-1]
    )


class Hub:
    def __init__(self, path: Path) -> None:
        self.path = path

    def _git(
        self, *args: str, ok: tuple[int, ...] = (0,), data: bytes | None = None, env: dict[str, str] | None = None
    ) -> str:
        return git(*args, ok=ok, data=data, env={"GIT_DIR": str(self.path), **(env or {})})

    # -- project setup ---------------------------------------------------------------------

    def create(self) -> None:
        if not (self.path / "HEAD").exists():
            git("init", "-q", "--bare", str(self.path))
        self._git("config", "gc.auto", "0")  # checkpoints must not disappear behind our back
        exclude = self.path / "info" / "exclude"
        exclude.parent.mkdir(exist_ok=True)
        exclude.write_text("\n".join(EXCLUDED) + "\n", encoding="utf-8")

    def import_source(self, repo: Path, branch: str) -> str:
        """Fetch the user's branch (read-only for their repository) and return its commit."""
        if git("rev-parse", "--verify", "-q", f"refs/heads/{branch}", cwd=repo, ok=(0, 1)).strip():
            self._git("fetch", "-q", "--no-tags", str(repo), f"+refs/heads/{branch}:refs/nexus/source/{branch}")
            return self.resolve(f"refs/nexus/source/{branch}")
        # Only a repository without any commit may start from nothing. A branch that was renamed or
        # mistyped must not, or the agents would build a new project instead of changing this one.
        if git("rev-list", "-n", "1", "--all", cwd=repo).strip():
            raise NexusError("{repo} has no branch {branch}", repo=repo, branch=branch)
        root = self.commit(EMPTY_TREE, [], "Start of project", when="1970-01-01T00:00:00Z")
        self.set_ref(f"refs/nexus/source/{branch}", root)
        return root

    def tidy(self) -> None:
        """Pack the objects of many checkpoints: every workspace starts with a copy of them. Git made this task to
        run beside other commands. It removes what it has packed only the next time."""
        if len(list(self.path.glob("objects/17/*"))) * 256 > LOOSE:  # how git itself estimates their number
            self._git("maintenance", "run", "--quiet", "--task=loose-objects")

    def comes_from(self, repo: Path, branch: str) -> bool:
        """Whether `repo` has the commit that was last imported from `branch`. If not, it is another repository."""
        known = self.ref(f"refs/nexus/source/{branch}")
        if not known or self.tree_of(known) == EMPTY_TREE:
            return True  # nothing to compare: the project began without a commit
        return bool(git("rev-parse", "--verify", "-q", f"{known}^{{commit}}", cwd=repo, ok=(0, 1, 128)).strip())

    # -- objects and refs ------------------------------------------------------------------

    def resolve(self, revision: str) -> str:
        return self._git("rev-parse", "--verify", f"{revision}^{{commit}}").strip()

    def tree_of(self, commit: str) -> str:
        return self._git("rev-parse", "--verify", f"{commit}^{{tree}}").strip()

    def parents(self, commit: str) -> list[str]:
        return self._git("rev-list", "--parents", "-n", "1", commit).split()[1:]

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
        return self._git("commit-tree", tree, *flags, "-F", "-", data=message.encode(), env=env).strip()

    def set_ref(self, ref: str, commit: str, expected: str | None = None) -> None:
        """Point `ref` at `commit`. With `expected`, only if the ref still has that value."""
        try:
            self._git("update-ref", ref, commit, *([expected] if expected else []))
        except GitError as error:
            raise Conflict(f"{ref} moved: {error}") from error

    def ref(self, name: str) -> str | None:
        return self._git("rev-parse", "--verify", "-q", name, ok=(0, 1)).strip() or None

    # -- workspaces ------------------------------------------------------------------------

    def create_workspace(self, commit: str, dest: Path, tree: str | None = None) -> None:
        """Build a new, independent working copy of `commit`.

        `tree` replaces the file content, which is how a merge with conflict markers is handed
        to an agent. Any leftover directory from an interrupted attempt is discarded.
        """
        if dest.exists():
            shutil.rmtree(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        # Hard links would let an agent write into the objects of the hub through its own copy.
        git("clone", "-q", "--local", "--no-hardlinks", "--no-checkout", "--no-tags", str(self.path), str(dest))
        git("checkout", "-q", "-B", "work", commit, cwd=dest)
        git("remote", "remove", "origin", cwd=dest)
        # Agents may commit locally. It has no effect on NEXUS, but it should not fail.
        git("config", "user.name", "NEXUS workspace", cwd=dest)
        git("config", "user.email", "workspace@localhost", cwd=dest)
        (dest / ".git" / "info" / "exclude").write_text("\n".join(EXCLUDED) + "\n", encoding="utf-8")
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
            self._git("read-tree", commit, env=env)
            self._git("checkout-index", "-a", "-q", f"--prefix={dest}/", env=env)
        finally:
            index.unlink(missing_ok=True)

    def snapshot(
        self, workspace: Path, index: Path, start: str, keep: Collection[str] = (), lenient: bool = False
    ) -> str:
        """Store the current files of `workspace` in the hub and return the tree id.

        Paths in `keep` stay as they are in `start`, whatever the workspace contains there.
        `index` speeds up the next snapshot. `lenient` skips unreadable files instead of failing.
        """
        # Only the daemon uses this index, so a lock can only be left over from a power failure.
        index.with_name(f"{index.name}.lock").unlink(missing_ok=True)
        env = {"GIT_DIR": str(self.path), "GIT_WORK_TREE": str(workspace), "GIT_INDEX_FILE": str(index)}
        if not index.exists():
            self._git("read-tree", start, env=env)
        flags, ok = (["--ignore-errors"], (0, 1)) if lenient else ([], (0,))
        kept = {_reachable(workspace, path) for path in keep}
        paths = "\0".join([".", *(f":(exclude,top,literal){path}" for path in sorted(kept))])
        flags += ["--pathspec-from-file=-", "--pathspec-file-nul"]
        try:
            git("add", "-A", *flags, cwd=workspace, ok=ok, env=env, data=paths.encode())
        except GitError as error:
            if "encod" not in str(error):
                raise
            # .gitattributes promises an encoding that a file does not have. Then every file is stored as it is.
            raw = {**env, "GIT_ATTR_SOURCE": EMPTY_TREE}
            git("add", "-A", *flags, cwd=workspace, ok=ok, env=raw, data=paths.encode())
        return self._git("write-tree", env=env).strip()

    def final_snapshot(
        self, workspace: Path, index: Path, start: str, keep: Collection[str] = ()
    ) -> tuple[str, list[str]]:
        """The last snapshot of a workspace: nobody is writing any more, and nothing may be missed.

        Returns the tree and the nested repositories whose files were included.
        """
        absorbed = self._absorb_nested_repos(workspace, start)
        index.unlink(missing_ok=True)  # earlier snapshots may have recorded such a repository as a pointer
        try:
            return self.snapshot(workspace, index, start, keep), absorbed
        except GitError:
            return self.snapshot(workspace, index, start, keep, lenient=True), absorbed
        finally:
            index.unlink(missing_ok=True)

    def _absorb_nested_repos(self, workspace: Path, start: str) -> list[str]:
        """Turn repositories that an agent created inside its workspace into plain directories.

        Git would record only a pointer to them, and their files would be lost. Project generators
        that run `git init` are the usual cause. Submodules of the project are left alone.
        """
        submodules = set(self.embedded_repos(start))
        absorbed = []
        for root, directories, files in os.walk(workspace):
            relative = Path(root).relative_to(workspace).as_posix()
            if relative in submodules:
                directories.clear()
                continue
            if relative != "." and ".git" in (*directories, *files):
                inner = Path(root, ".git")
                shutil.rmtree(inner) if inner.is_dir() and not inner.is_symlink() else inner.unlink()
                absorbed.append(relative)
            directories[:] = [d for d in directories if d not in (".git", "node_modules", ".venv")]
        return absorbed

    def apply(self, workspace: Path, patch: str, strip: int) -> None:
        """Apply a patch to a workspace, all or nothing. Git refuses paths that lead out of it."""
        env = {"GIT_DIR": str(self.path), "GIT_WORK_TREE": str(workspace)}
        try:
            git("apply", "--whitespace=nowarn", f"-p{strip}", "-", cwd=workspace, env=env, data=patch.encode())
        except GitError as error:
            raise NexusError("The patch does not fit: {error}", error=error) from error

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
        return [
            Change(path, status[0], *stats.get(path, (0, 0)))
            for status, path in zip(parts[::2], parts[1::2], strict=True)
        ]

    def diff(self, old: str, new: str, path: str | None = None, *options: str) -> str:
        only = ["--", f":(literal){path}"] if path else []
        return self._git("diff", "--no-color", "--no-ext-diff", "--no-textconv", *options, old, new, *only)

    def diffs(self, old: str, new: str, path: str | None = None) -> dict[str, str]:
        """The diff of each file. Without renames, so that every path in `changes` has one."""
        found: dict[str, str] = {}
        for part in re.split(r"^(?=diff --git )", self.diff(old, new, path, "--no-renames"), flags=re.MULTILINE):
            if part:
                name = _path_in(part.partition("\n")[0])
                found[name] = found.get(name, "") + part  # a file that turns into a link has two parts
        return found

    def _entries(self, commit: str, *only: str) -> dict[str, str]:
        """Path -> "mode type object" of everything in a commit or tree, or of these paths."""
        entries = self._git("ls-tree", "-r", "-z", commit, *only).split("\0")
        return {path: what for what, _, path in (entry.partition("\t") for entry in entries if entry)}

    def files(self, commit: str, *only: str) -> list[str]:
        return [path for path, what in self._entries(commit, *only).items() if " blob " in what]

    def embedded_repos(self, commit: str) -> list[str]:
        """Paths recorded as nested repositories: their content is NOT part of the snapshot."""
        return [path for path, what in self._entries(commit).items() if " commit " in what]

    def with_files_of(self, source: str, commit: str, paths: Collection[str]) -> str:
        """The tree of `commit`, but `paths` are as they were in `source`, or gone if it does not have them."""
        old, absent = self._entries(source), f"0 blob {'0' * 40}"
        gone_first = sorted(paths, key=lambda path: path in old)  # a directory may have to make room for a file
        lines = "".join(f"{old.get(path, absent)}\t{path}\0" for path in gone_first)
        with tempfile.TemporaryDirectory() as directory:
            env = {"GIT_INDEX_FILE": f"{directory}/index"}
            self._git("read-tree", commit, env=env)
            self._git("update-index", "-z", "--index-info", data=lines.encode(), env=env)
            return self._git("write-tree", env=env).strip()

    def read_file(self, commit: str, path: str) -> str:
        return self._git("cat-file", "blob", f"{commit}:{path}")

    def open_file(self, commit: str, path: str) -> tuple[int, Iterator[bytes]] | None:
        """Size and content of a file, or None if it is not there."""
        _, kind, name = self._entries(commit, path).get(path, "- - -").split()
        return (
            (int(self._git("cat-file", "-s", name)), self._stream("cat-file", "blob", name)) if kind == "blob" else None
        )

    def archive(self, commit: str) -> Iterator[bytes]:
        """All files of `commit` as a zip file, also those that a project leaves out of its own archives."""
        (self.path / "info" / "attributes").write_text("* -export-ignore -export-subst\n", encoding="utf-8")
        return self._stream("archive", "--format=zip", self.resolve(commit))

    def _stream(self, *args: str) -> Iterator[bytes]:
        """What a command prints, in pieces, because it may be large."""
        command = ["git", *SETTINGS, *args]
        with subprocess.Popen(command, env=_env({"GIT_DIR": str(self.path)}), stdout=subprocess.PIPE) as process:
            assert process.stdout
            try:
                while part := process.stdout.read(1 << 20):
                    yield part
            finally:
                process.kill()  # if whoever wanted it has gone away

    # -- the user's repository -------------------------------------------------------------

    def publish(self, repo: Path, commit: str, wanted: str) -> str:
        """Add `commit` to the user's repository as a new branch, called `wanted` if that is free.

        Returns the name of the branch. Never moves an existing branch or the checkout.
        """
        lines = git("for-each-ref", "--format=%(objectname) %(refname:lstrip=2)", "refs/heads", cwd=repo).splitlines()
        heads = {name: head for head, _, name in (line.partition(" ") for line in lines)}
        if wanted.split("/")[0] in heads:  # git cannot have a branch `nexus` beside `nexus/result`
            wanted = wanted.replace("/", "-")
        for number in itertools.count(1):
            branch = wanted if number == 1 else f"{wanted}-{number}"
            if heads.get(branch) == commit:  # an earlier attempt got this far
                return branch
            if not any(name == branch or name.startswith(f"{branch}/") for name in heads):
                break
        self.set_ref("refs/nexus/publish", commit)
        # Only the branch: maintenance afterwards would repack and prune, without the settings of the user.
        quiet = ["--no-tags", "--no-write-fetch-head", "--no-auto-maintenance"]
        git("fetch", "-q", *quiet, str(self.path), f"refs/nexus/publish:refs/heads/{branch}", cwd=repo)
        return branch


def _reachable(workspace: Path, path: str) -> str:
    """The part of `path` that exists as written. Git refuses to name anything behind a link, and a
    file where a directory belongs would replace what is kept, so then that entry itself is left out."""
    parts = path.split("/")
    for length in range(1, len(parts)):
        above = workspace.joinpath(*parts[:length])
        if above.is_symlink() or above.is_file():
            return "/".join(parts[:length])
    return path


def linux_path(given: Path | str) -> Path:
    """A path the way Windows copies it, as WSL sees it: "C:\\code\\app" or \\\\wsl.localhost\\Ubuntu\\home\\me\\app."""
    text = str(given).strip().strip('"')
    if on_drive := re.fullmatch(r"([A-Za-z]):[\\/](.*)", text):
        return Path("/mnt", on_drive[1].lower(), on_drive[2].replace("\\", "/"))
    if shared := re.fullmatch(r"\\\\wsl(?:\.localhost|\$)\\[^\\]+(.*)", text, re.IGNORECASE):
        return Path(shared[1].replace("\\", "/") or "/")
    return Path(text)


def create_repository(path: Path, branch: str) -> None:
    """An empty repository in a new or an empty directory, for a project that begins with NEXUS."""
    if path.exists() and (not path.is_dir() or any(path.iterdir())):
        raise NexusError("{path} is not empty, so there can be no new repository", path=path)
    git("init", "-q", "-b", branch, str(path))


def inspect_repository(path: Path) -> tuple[Path, str]:
    """Return the top level and current branch of a user's repository."""
    try:
        path = path.expanduser().resolve()
        found = path.is_dir()
    except (OSError, RuntimeError):  # a name that is too long, or the home directory of nobody
        found = False
    if not found:
        raise NexusError("{path} is not a directory", path=clip(str(path), 300))
    try:
        top = Path(git("rev-parse", "--show-toplevel", cwd=path).strip())
        branch = git("symbolic-ref", "--short", "-q", "HEAD", cwd=path, ok=(0, 1)).strip()
    except GitError as error:
        if "dubious ownership" in str(error):
            raise NexusError("{path} belongs to another user, and git does not trust it", path=path) from error
        raise NexusError("{path} is not a usable git repository: {error}", path=path, error=error) from error
    if not branch:
        raise NexusError("{path} has a detached HEAD. Check out a branch first.", path=path)
    return top, branch


def _as_user(repo: Path, *args: str) -> str:
    """What git says to the user there, with their own settings. Nothing if it cannot."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    if not repo.is_dir():
        return ""
    return subprocess.run(["git", *args], cwd=repo, env=env, capture_output=True, text=True, check=False).stdout


def uncommitted(repo: Path) -> int:
    """How many changes are not in the last commit. The line ends that Windows writes are none. Without its optional
    locks, git changes nothing there."""
    return len(_as_user(repo, "--no-optional-locks", "-c", "core.autocrlf=input", "status", "--porcelain").splitlines())


def identity_of(repo: Path) -> tuple[str, str]:
    """The identity the user commits with in this repository, or a neutral one."""
    name, email = (_as_user(repo, "config", key).strip() for key in ("user.name", "user.email"))
    return (name, email) if name and email else NEXUS_IDENTITY
