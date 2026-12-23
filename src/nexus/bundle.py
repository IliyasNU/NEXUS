"""Handoff bundles for collaborators that NEXUS cannot reach: ChatGPT dots, Claude Duet, a person.

A bundle is a zip file with the brief and the project. The answer comes back as a git patch or as a
zip file with the changed files, lands in the run's workspace, and is then checked like any other
work. What comes back is untrusted input.
"""

from __future__ import annotations

import io
import os
import re
import stat
import zipfile
from pathlib import Path, PurePosixPath

from .engine.handoff import read_brief
from .git import Hub
from .util import NexusError

LIMIT = 200 * 1024 * 1024
SKIPPED = {".git", ".nexus", "node_modules", ".venv", "__pycache__"}
RETURN = """
## How to return your work

You received this as a zip file: this brief, and the project in the directory `project`.
Return one of the following:

- a git patch (`git diff`) with paths relative to `project`, or
- a zip file with the complete new content of every file you changed or added, at the same paths.
  Deletions need a patch.

Add a short summary: what is done, what is open, and which decisions the next person must know.
Do not include files you did not change.
"""


def export(workspace: Path) -> bytes:
    """The brief and the files of a workspace as a zip file."""
    brief = read_brief(workspace)
    brief = re.sub(r"2\. Keep `\.nexus/PROGRESS\.md`.*?\n(?=3\.)", "", brief, flags=re.S)  # nobody could read it
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("BRIEF.md", brief + RETURN)
        for root, directories, files in os.walk(workspace):
            directories[:] = sorted(d for d in directories if d not in SKIPPED)
            for name in sorted(files):
                path = Path(root, name)
                if path.is_file() and not path.is_symlink():
                    archive.write(path, f"project/{path.relative_to(workspace).as_posix()}")
    return out.getvalue()


def apply_patch(hub: Hub, workspace: Path, patch: str) -> list[str]:
    """Apply a git patch to the workspace. All or nothing."""
    if re.search(r"^@@ .*\r$", patch, re.M):  # an editor gave the patch Windows line ends, not just the files in it
        patch = patch.replace("\r\n", "\n")
    text = patch if patch.endswith("\n") else patch + "\n"
    names = re.findall(r"^\+\+\+ (?:b/)?(\S.*?)\t?$", text, re.M) + re.findall(r"^--- (?:a/)?(\S.*?)\t?$", text, re.M)
    changed = sorted({n.removeprefix("project/") for n in names if n != "/dev/null"})
    if not changed:
        raise NexusError("This is not a git patch")
    strip = 1 + all(n.startswith("project/") for n in names if n != "/dev/null")
    if not re.search(r"^(\+\+\+ b/|--- a/)", text, re.M):
        strip -= 1  # made without the usual prefixes
    hub.apply(workspace, text, strip)
    return changed


def unpack(workspace: Path, data: bytes) -> list[str]:
    """Copy the files of a zip archive into the workspace, replacing what is there."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as error:
        raise NexusError("This is not a zip file") from error
    with archive:
        entries = [i for i in archive.infolist() if not i.is_dir()]
        if sum(i.file_size for i in entries) > LIMIT:
            raise NexusError("The archive is too large")
        inside = [i for i in entries if i.filename.startswith("project/")]
        chosen: list[tuple[PurePosixPath, zipfile.ZipInfo]] = []
        for info in inside or entries:
            path = PurePosixPath(info.filename.removeprefix("project/") if inside else info.filename)
            if (
                path.is_absolute()
                or ".." in path.parts
                or "\\" in info.filename
                or stat.S_ISLNK(info.external_attr >> 16)
            ):
                raise NexusError("The archive contains an unsafe path: {path}", path=info.filename)
            if not SKIPPED & set(path.parts) and str(path) != "BRIEF.md":
                chosen.append((path, info))
        if not chosen:
            raise NexusError("The archive contains no project files")
        for path, info in chosen:
            target = workspace
            for part in path.parts[:-1]:  # never through a link that leads out of the workspace
                target = target / part
                if target.is_symlink() or target.is_file():
                    target.unlink()
                target.mkdir(exist_ok=True)
            target = target / path.name
            if target.is_dir() and not target.is_symlink():
                raise NexusError("{path} is a directory in the project", path=path)
            executable = target.is_file() and os.access(target, os.X_OK)
            target.unlink(missing_ok=True)
            target.write_bytes(archive.read(info))
            if executable:
                target.chmod(0o755)
    return sorted(str(path) for path, _ in chosen)
