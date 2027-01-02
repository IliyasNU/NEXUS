"""Where a path that an agent has named really ends up. Text says little on Windows, so final paths are compared."""

from __future__ import annotations

import os
import re
from pathlib import Path

NOWHERE = {"/dev/null", "nul", "$null", "/dev/stdout", "/dev/stderr", "&1", "&2"}


def final(path: str, cwd: str) -> str | None:
    """The path after links, junctions, 8.3 names and `..`, also if it does not exist yet. None if nobody can tell."""
    text = path.strip().strip("\"'")
    if not text or "\0" in text:
        return None
    if text == "~" or text.startswith(("~/", "~\\")):
        text = str(Path.home()) + text[1:]
    if found := re.match(r"^/([A-Za-z])(/.*)?$", text):  # Git Bash: /c/Users
        text = f"{found.group(1)}:{found.group(2) or '/'}"
    elif text.startswith("/") and not text.startswith("//"):  # /tmp and the like: the world of Git Bash
        return None
    text = text.replace("/", "\\")
    if text.startswith("\\\\?\\UNC\\"):
        text = "\\\\" + text[8:]
    elif text.startswith("\\\\?\\"):
        text = text[4:]
    elif text.startswith(("\\\\.\\", "\\??\\")):  # devices
        return None
    drive, rest = os.path.splitdrive(text)
    if ":" in rest or (drive and not drive.startswith("\\\\") and not rest.startswith("\\")):
        return None  # a second stream of a file, or `C:name`, which depends on more than this folder
    if rest.startswith("\\") and not drive:
        text = os.path.splitdrive(cwd)[0] + rest
    # Windows drops dots and blanks at the end of a name: `.git.` is `.git`.
    parts = [part if set(part) <= {"."} else part.rstrip(". ") or part for part in text.split("\\")]
    try:
        real = os.path.realpath(os.path.join(cwd, "\\".join(parts)))
    except (OSError, ValueError):
        return None
    return real.removeprefix("\\\\?\\") if not real.startswith("\\\\?\\UNC\\") else "\\\\" + real[8:]


def inside(path: str, root: str) -> bool:
    """Both final."""
    a, b = os.path.normcase(path).rstrip("\\"), os.path.normcase(root).rstrip("\\")
    return a == b or a.startswith(b + "\\")
