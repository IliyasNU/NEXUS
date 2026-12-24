"""Optional OS-level isolation with bubblewrap (ADR 0005).

Inside, everything is read-only except the workspace, a private /tmp, package caches and the
CLI's own sign-in and data, without its settings. Not visible at all: the NEXUS home with its token
and database, common credential stores, the sign-in data of other agents, the conversations of the
user's own sessions, and the sockets below /run and /mnt that lead out of the sandbox (Docker, D-Bus,
systemd, Windows interop).

The network stays available, because agents have to reach their provider. This keeps mistakes
and curiosity in check. It is not a cage for hostile software.
"""

from __future__ import annotations

import functools
import os
import shutil
import subprocess
import sys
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
OWN = (sys.prefix, str(Path(__file__).parent))  # the simulated agents are part of NEXUS
# What tells a CLI how to behave and what to run. The sessions the user starts read the same files,
# and those have no sandbox: a hook written here would be a way out.
SETTINGS = """
settings.json settings.local.json remote-settings.json config.json hooks.json mcp.json mcp_config.json
keybindings.json trustedFolders.json .claude.json .env
hooks plugins extensions commands prompts agents skills rules policies output-styles workflows bin local packages
""".split()
# Instructions, settings and scripts of any name, such as a status line or what a CLAUDE.md imports.
SOURCES = ".md .toml .yaml .yml .sh .bash .zsh .fish .py .js .mjs .cjs .ts .rb .pl .lua".split()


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


def _existing(*paths: str) -> list[Path]:
    return [path for raw in paths if (path := Path(raw).expanduser().resolve()).exists()]


def replaceable(state_paths: list[str]) -> list[Path]:
    """Settings that are links, as tools for dotfiles make them. Nothing can be mounted over a link, so an agent could
    put a file of its own in place of it."""
    found = [path for directory in _existing(*state_paths) for path in directory.glob("*") if path.is_symlink()]
    return sorted(path for path in found if path.name in SETTINGS or path.suffix in SOURCES)


def _own_state(directory: Path) -> list[str]:
    """The state directory of a CLI: writable, because it renews its sign-in there, with exceptions."""
    args = ["--bind", str(directory), str(directory)]
    for path in sorted(directory.glob("*")):
        if path.is_symlink():
            continue  # what it points to is read-only already
        source = path.is_file() and (path.suffix in SOURCES or os.access(path, os.X_OK))
        if path.name in SETTINGS or source:
            args += ["--ro-bind", str(path), str(path)]
        elif path.is_dir():  # conversations, shell snapshots, tools: a run needs none of it and leaves none
            args += ["--tmpfs", str(path)]
    return args


def prefix(
    *,
    home: Path,
    writable: list[Path],
    state_paths: list[str],
    hidden: list[str] | None = None,
    extra: list[str] | None = None,
) -> list[str]:
    """Command prefix that runs a program in the sandbox. Later rules win over earlier ones.
    `extra` are directories that the user has opened for an agent."""
    args = ["bwrap", "--die-with-parent", "--unshare-pid", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc"]
    args += ["--tmpfs", "/tmp"]
    for path in _existing(*OWN):
        if path.is_relative_to("/tmp"):  # somebody tries out a copy there
            args += ["--ro-bind", str(path), str(path)]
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
    for path in _existing(*CACHES, *(extra or [])):
        args += ["--bind", str(path), str(path)]
    args += ["--tmpfs", str(home)]
    for path in _existing(*state_paths):  # an agent with a sign-in of its own has it below the NEXUS home
        args += _own_state(path)
    for path in writable:
        args += ["--bind", str(path), str(path)]
    return [*args, "--"]
