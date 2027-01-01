"""NEXUS without a terminal: what `nexus start`, `stop`, `open` and `autostart` do.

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
WINDOWS_DRIVE = Path("/mnt/c")
DESKTOP_REACHES = ("Ubuntu", 8787)  # the distribution and the port are fixed in desktop/Nexus.cs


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
    command = shlex.join([sys.executable, "-m", "nexus", "serve", "--quiet"])
    path = config.home / "serve.sh"
    ending = f"exec {command} >>{shlex.quote(str(log_file(config)))} 2>&1"
    text = ["#!/bin/sh", "# Written by `nexus start`, each time anew.", *lines, ending]
    write_atomic(path, "\n".join(text) + "\n", 0o700)
    return path


def autostart(config: Config, on: bool) -> None:
    """Start NEXUS whenever the user signs in: to Windows if this is WSL, otherwise to Linux."""
    script = launcher(config)
    if on_wsl():
        if not _powershell("; ".join(["$ErrorActionPreference = 'Stop'", *_at_sign_in(config, script, on)])):
            raise NexusError("Windows did not allow it")
        return
    unit = Path.home() / ".config" / "systemd" / "user" / "nexus.service"
    if on:
        unit.parent.mkdir(parents=True, exist_ok=True)
        # The processes of the agents belong to the service. They have to survive when NEXUS alone is stopped.
        service = ["[Service]", f'ExecStart="{script}"', "KillMode=process"]
        unit.write_text(
            "\n".join(["[Unit]", "Description=NEXUS", *service, "[Install]", "WantedBy=default.target", ""])
        )
    done = subprocess.run(
        ["systemctl", "--user", "enable" if on else "disable", unit.name], capture_output=True, text=True, check=False
    )
    if not on:
        unit.unlink(missing_ok=True)
    if on and done.returncode:
        raise NexusError("systemd did not allow it: {why}", why=done.stderr.strip())


def _desktop_matches(config: Config) -> bool:
    if (os.environ["WSL_DISTRO_NAME"], config.port) != DESKTOP_REACHES:
        return False
    if config.home != (Path.home() / ".nexus").resolve():
        return False
    # Desktop omits -u. If we cannot verify the default account, keep the explicit launcher.
    try:
        user = subprocess.check_output(
            ["wsl.exe", "-d", "Ubuntu", "--cd", "~", "--exec", "id", "-un"], stderr=subprocess.DEVNULL, timeout=5
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return user.strip() == getpass.getuser().encode()


def _at_sign_in(config: Config, script: Path, on: bool) -> list[str]:
    """The steps for PowerShell. NEXUS Desktop starts in the tray, if it is installed and would reach this NEXUS.
    Otherwise a hidden PowerShell starts a hidden `wsl.exe`: a shortcut alone can only minimise its window."""
    link = "([Environment]::GetFolderPath('Startup') + '\\NEXUS.lnk')"
    if not on:
        run = "'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Run'"  # set in the menu of NEXUS Desktop
        return [
            f"if (Test-Path -LiteralPath {link}) {{ Remove-Item -LiteralPath {link} }}",
            f"if ((Test-Path {run}) -and (Get-Item {run}).GetValue('NEXUS')) {{ Remove-ItemProperty {run} NEXUS }}",
        ]
    hidden = "-WindowStyle Hidden"
    alone = [
        f"$link.Arguments = {_quoted(' '.join(_under_wsl(script)))}",
        "$one = [string][char]39; $two = [string][char]34",  # quotes: this text passes through several shells itself
        "$inner = $link.Arguments.Replace($one, $one + $one).Replace($two, '\\' + $two)",
        f"$inner = 'Start-Process {hidden} wsl.exe -ArgumentList ' + $one + $inner + $one",
        "$link.TargetPath = $env:SystemRoot + '\\System32\\WindowsPowerShell\\v1.0\\powershell.exe'",
        f"$link.Arguments = '-NoProfile {hidden} -Command ' + $two + $inner + $two",
        "$link.WindowStyle = 7",  # minimised, for the moment until PowerShell hides itself
    ]
    choice = "; ".join(alone)
    if _desktop_matches(config):
        desktop = "$link.TargetPath = $app; $link.Arguments = '--minimized'; $link.WindowStyle = 1"
        choice = f"if (Test-Path -LiteralPath $app) {{ {desktop} }} else {{ {choice} }}"
    return [
        "$app = [Environment]::GetFolderPath('LocalApplicationData') + '\\NEXUS\\Desktop\\NEXUS.exe'",
        f"$link = (New-Object -ComObject WScript.Shell).CreateShortcut({link})",
        choice,
        "$link.Save()",
    ]


def on_wsl() -> bool:
    return bool(os.environ.get("WSL_DISTRO_NAME"))


def free_space(config: Config) -> int:
    """What is left for NEXUS. The disk of a distribution is a file that grows on a drive of Windows, and that drive
    is full long before the terabyte that Linux sees."""
    places = [config.home, *([WINDOWS_DRIVE] if on_wsl() and WINDOWS_DRIVE.exists() else [])]
    return min(shutil.disk_usage(place).free for place in places)


def _from_windows(script: Path) -> bool:
    return _powershell(
        f"Start-Process -WindowStyle Hidden wsl.exe -ArgumentList {_quoted(' '.join(_under_wsl(script)))}"
    )


def _under_wsl(script: Path) -> list[str]:
    """What `wsl.exe` has to be told to run the script, in the quotes of the Windows command line."""
    command = ["-d", os.environ["WSL_DISTRO_NAME"], "-u", getpass.getuser(), "--exec", str(script)]
    return [f'"{part}"' if " " in part else part for part in command]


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
