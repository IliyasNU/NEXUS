"""NEXUS without a terminal: what `nexus start`, `nexus stop` and `nexus open` do.

WSL needs its own way. Windows ends a distribution a few seconds after the last program that was started from
Windows has gone, whatever is still running inside, services included. So there `nexus serve` runs under a hidden
`wsl.exe` of its own. If Windows cannot be reached, it is an ordinary background process.
"""

from __future__ import annotations

import getpass
import os
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

from .agents.base import SAFE_ENV
from .config import Config
from .engine.engine import daemon_running
from .util import NexusError, write_atomic

LOG_LIMIT = 5 * 1024 * 1024
PATIENCE = 20.0
STOPPING = 45.0


def log_file(config: Config) -> Path:
    return config.home / "serve.log"


def start(config: Config) -> bool:
    """Start the daemon so that it outlives this terminal. False: under WSL, it ends with the last window."""
    log = log_file(config)
    if log.exists() and log.stat().st_size > LOG_LIMIT:
        log.replace(log.with_suffix(".log.old"))
    script = launcher(config)
    if on_wsl() and _from_windows(script) and _answers(config, None):
        return True
    before = log.stat().st_size if log.exists() else 0
    process = subprocess.Popen([str(script)], cwd=config.home, stdin=subprocess.DEVNULL, start_new_session=True)
    if not _answers(config, process):
        with open(log, "rb") as written:
            written.seek(before)
            said = written.read().decode(errors="replace").strip().split("\n")[-1]
        raise NexusError("NEXUS did not start: {why}", why=said or f"see {log}")
    return not on_wsl()


def stop(config: Config) -> bool:
    """End the daemon. Agents go on, and the next start picks them up. False if there was nothing to end."""
    if not daemon_running(config.home):
        return False
    number = (config.home / "daemon.lock").read_text().strip()
    if not number:  # held by a version that did not write it down
        raise NexusError("NEXUS runs in another terminal. Stop it there with Ctrl+C")
    os.kill(int(number), signal.SIGTERM)
    deadline = time.monotonic() + STOPPING
    while daemon_running(config.home):
        if time.monotonic() > deadline:
            raise NexusError("NEXUS is still finishing its last step. Try again in a moment")
        time.sleep(0.1)
    return True


def open_page(url: str) -> None:
    """In the browser of Windows, if this is WSL: Linux has none there."""
    if not (on_wsl() and _powershell(f"Start-Process {_quoted(url)}")):
        webbrowser.open(url)


def launcher(config: Config) -> Path:
    """A script that starts `nexus serve` with the environment of this terminal. Whatever runs it later, such as
    Windows or systemd, knows neither the PATH, where the programs of the agents are, nor a proxy."""
    names = [n for n in os.environ if n in SAFE_ENV or n.startswith(("NEXUS_", "LC_"))]
    kept = {n: os.environ[n] for n in sorted(names) if not n.startswith("WSL_")}  # those belong to one window
    lines = [f"export {name}={shlex.quote(value)}" for name, value in {**kept, "NEXUS_HOME": str(config.home)}.items()]
    command = f"{shlex.join([sys.executable, '-m', 'nexus', 'serve'])} >>{shlex.quote(str(log_file(config)))} 2>&1"
    path = config.home / "serve.sh"
    text = ["#!/bin/sh", "# Written by `nexus start`, each time anew.", *lines, f"exec {command}"]
    write_atomic(path, "\n".join(text) + "\n", 0o700)
    return path


def on_wsl() -> bool:
    return bool(os.environ.get("WSL_DISTRO_NAME"))


def _from_windows(script: Path) -> bool:
    command = ["-d", os.environ["WSL_DISTRO_NAME"], "-u", getpass.getuser(), "--exec", str(script)]
    given = ",".join(_quoted(f'"{part}"' if " " in part else part) for part in command)
    return _powershell(f"Start-Process -WindowStyle Hidden wsl.exe -ArgumentList {given}")


def _powershell(command: str) -> bool:
    """Run something on the Windows side. False if there is no way there."""
    known = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
    program = shutil.which("powershell.exe") or (known if Path(known).exists() else None)
    if not program:
        return False
    try:
        done = subprocess.run(
            [program, "-NoProfile", "-Command", command], capture_output=True, timeout=30, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0


def _quoted(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _answers(config: Config, process: subprocess.Popen[bytes] | None) -> bool:
    """Wait until a browser could connect, or until it is clear that it never will."""
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(config.host, config.host)
    deadline = time.monotonic() + PATIENCE
    while time.monotonic() < deadline:
        ended = process is not None and process.poll() is not None
        if daemon_running(config.home):  # perhaps one that Windows has started after all
            try:
                socket.create_connection((host, config.port), 1).close()
                return True
            except OSError:
                pass
        elif ended:
            return False
        time.sleep(0.1)
    return False
