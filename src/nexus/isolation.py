"""Optional OS-level isolation with bubblewrap (ADR 0005).

Inside, the whole file system is read-only except the workspace, a private /tmp and the paths
the CLI needs for its own state. The NEXUS home, with its token and database, is not visible.
The network stays available, because agents have to reach their provider.
"""

from __future__ import annotations

import functools
import shutil
import subprocess
from pathlib import Path

from .util import NexusError

# Package manager caches: without them every install starts from zero or fails.
CACHES = ("~/.cache", "~/.npm")


@functools.cache
def works() -> tuple[bool, str]:
    """Whether bubblewrap can create a sandbox here, and why not."""
    if not shutil.which("bwrap"):
        return False, "bubblewrap is not installed (sudo apt install bubblewrap)"
    test = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--unshare-pid", "true"]
    result = subprocess.run(test, capture_output=True, text=True, check=False)
    return result.returncode == 0, result.stderr.strip()


def enabled(mode: str) -> bool:
    if mode == "none":
        return False
    ok, why = works()
    if mode == "bwrap" and not ok:
        raise NexusError(f"isolation = 'bwrap' is configured but does not work: {why}")
    return ok


def prefix(*, home: Path, writable: list[Path], state_paths: list[str]) -> list[str]:
    """Command prefix that runs a program in the sandbox."""
    args = ["bwrap", "--die-with-parent", "--unshare-pid", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc"]
    args += ["--tmpfs", "/tmp"]
    for raw in (*CACHES, *state_paths):
        path = Path(raw).expanduser()
        if path.exists():
            args += ["--bind", str(path), str(path)]
    args += ["--tmpfs", str(home)]
    for path in writable:
        args += ["--bind", str(path), str(path)]
    return [*args, "--"]
