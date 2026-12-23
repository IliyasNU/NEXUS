"""Optional OS-level isolation with bubblewrap (ADR 0005).

Inside, everything is read-only except the workspace, a private /tmp, package caches and the
CLI's own state. Not visible at all: the NEXUS home with its token and database, common
credential stores, the sign-in data of other agents, and the sockets below /run and /mnt that
lead out of the sandbox (Docker, D-Bus, systemd, Windows interop).

The network stays available, because agents have to reach their provider. This keeps mistakes
and curiosity in check. It is not a cage for hostile software.
"""

from __future__ import annotations

import functools
import shutil
import subprocess
from pathlib import Path

from .util import NexusError

# Package manager caches: without them every install starts from zero or fails.
CACHES = ("~/.cache", "~/.npm")
SECRETS = """
~/.ssh ~/.gnupg ~/.aws ~/.azure ~/.kube ~/.docker ~/.config/gcloud ~/.config/gh ~/.git-credentials ~/.netrc
~/.npmrc ~/.pypirc ~/.password-store ~/.local/share/keyrings ~/.mozilla ~/.config/google-chrome ~/.config/chromium
~/.config/git/credentials ~/.cargo/credentials ~/.cargo/credentials.toml
""".split()
SOCKETS = ("/run", "/mnt")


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
        raise NexusError("isolation = 'bwrap' is configured but does not work: {why}", why=why)
    return ok


def prefix(*, home: Path, writable: list[Path], state_paths: list[str], hidden: list[str] | None = None) -> list[str]:
    """Command prefix that runs a program in the sandbox. Later rules win over earlier ones."""
    args = ["bwrap", "--die-with-parent", "--unshare-pid", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc"]
    args += ["--tmpfs", "/tmp"]
    empty = home / ".empty"
    empty.touch()
    for raw in (*SOCKETS, *SECRETS, *(hidden or [])):
        path = Path(raw).expanduser().resolve()
        if path.is_dir():
            args += ["--tmpfs", str(path)]
        elif path.exists():
            args += ["--ro-bind", str(empty), str(path)]
    resolver = Path("/etc/resolv.conf").resolve()
    if resolver.exists() and str(resolver).startswith(SOCKETS):  # so on WSL and with systemd-resolved
        args += ["--ro-bind", str(resolver), str(resolver)]
    for raw in (*CACHES, *state_paths):
        path = Path(raw).expanduser().resolve()
        if path.exists():
            args += ["--bind", str(path), str(path)]
    args += ["--tmpfs", str(home)]
    for path in writable:
        args += ["--bind", str(path), str(path)]
    return [*args, "--"]
