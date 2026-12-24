"""NEXUS as a process: starting, refusing to start, and stopping, in a terminal and in the background."""

from __future__ import annotations

import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest
from sqlalchemy.exc import OperationalError

from lab import Lab
from nexus import db, isolation
from nexus.daemon import Daemon


def free_port() -> int:
    with socket.create_server(("127.0.0.1", 0)) as sock:
        return int(sock.getsockname()[1])


@pytest.fixture
def serve(tmp_path, database_url):
    """Start `nexus serve` and wait for its link, or for its end."""
    started: list[subprocess.Popen[str]] = []

    def start(home: Path = tmp_path / "home", port: int = 0, **env: str) -> tuple[subprocess.Popen[str], str]:
        settings = {"NEXUS_HOME": str(home), "NEXUS_DATABASE_URL": database_url, "NEXUS_PORT": str(port), **env}
        process = subprocess.Popen(
            [sys.executable, "-m", "nexus", "serve"], env={**os.environ, **settings}, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )  # fmt: skip
        started.append(process)
        assert process.stdout
        return process, process.stdout.readline()

    yield start
    for process in started:
        process.kill()
        process.communicate()


def test_ctrl_c_ends_everything_quietly_also_with_an_open_dashboard(serve):
    process, link = serve(port=(port := free_port()))
    found = re.search(rf"http://localhost:{port}/#token=(\S+)", link)
    assert found, link
    headers = {"Authorization": f"Bearer {found[1]}"}
    # The link is printed once a browser can connect, so this needs no second try.
    with httpx.stream("GET", f"http://127.0.0.1:{port}/api/stream", headers=headers, timeout=20) as stream:
        lines = stream.iter_lines()
        assert next(lines) == "retry: 2000"
        assert httpx.get(f"http://127.0.0.1:{port}/api/state", headers=headers).json()["system"]["running"]
        asked = time.monotonic()
        process.send_signal(signal.SIGINT)
        assert not [line for line in lines if line.startswith("event: error")]  # the stream ends
    _, errors = process.communicate(timeout=20)
    assert (process.returncode, errors) == (0, "")
    assert time.monotonic() - asked < 10


def test_a_second_nexus_does_not_start(serve, tmp_path):
    port = free_port()
    assert "#token=" in serve(port=port)[1]
    for home, said in ((tmp_path / "home", "уже запущен"), (tmp_path / "other", f"Порт {port} занят")):
        second, output = serve(home=home, port=port)
        _, errors = second.communicate(timeout=20)
        assert (second.returncode, output) == (1, "")  # above all: no link that leads to the other one
        assert said in errors and "Traceback" not in errors


def test_nexus_does_not_start_without_the_sandbox_the_user_insists_on(serve, tmp_path):
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "bwrap").write_text("#!/bin/sh\necho no namespaces here >&2\nexit 1\n")
    (tmp_path / "bin" / "bwrap").chmod(0o755)
    path = f"{tmp_path / 'bin'}:{os.environ['PATH']}"
    refused, output = serve(port=free_port(), PATH=path, NEXUS_ISOLATION="bwrap")
    _, errors = refused.communicate(timeout=20)
    assert (refused.returncode, output) == (1, "") and "no namespaces here" in errors
    assert "#token=" in serve(port=free_port(), PATH=path)[1]  # `auto` takes what there is


@pytest.fixture
def background(tmp_path, database_url, monkeypatch):
    """The commands that need no terminal of their own, and an end for what they started."""
    home, port = tmp_path / "home", free_port()
    monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)  # no test may put something into the real startup folder

    def call(command: str, code: int = 0, **env: str) -> str:
        settings = {"NEXUS_HOME": str(home), "NEXUS_DATABASE_URL": database_url, "NEXUS_PORT": str(port), **env}
        done = subprocess.run(
            [sys.executable, "-m", "nexus", *command.split()], env={**os.environ, **settings},
            capture_output=True, text=True,
            timeout=60, check=False,
        )  # fmt: skip
        assert done.returncode == code, done.stdout + done.stderr
        return done.stdout + done.stderr

    yield call
    call("stop")


def answers(output: str) -> bool:
    found = re.search(r"http://localhost:(\d+)/#token=(\S+)", output)
    assert found, output
    headers = {"Authorization": f"Bearer {found[2]}"}
    state = httpx.get(f"http://127.0.0.1:{found[1]}/api/state", headers=headers).json()
    return bool(state["system"]["running"])


def test_in_the_background(background, tmp_path):
    started = background("start")
    assert answers(started) and "nexus stop" in started
    assert "уже работает" in background("start")
    assert answers(background("restart") + background("start"))
    assert "остановлен" in background("stop") and "не запущен" in background("stop")
    script = (tmp_path / "home" / "serve.sh").read_text()
    assert f"export NEXUS_HOME={tmp_path / 'home'}" in script and "export PATH=" in script
    assert (tmp_path / "home" / "serve.sh").stat().st_mode & 0o077 == 0  # the address of a database can be in there


def test_the_background_says_why_it_did_not_start(background):
    port = free_port()
    with socket.create_server(("127.0.0.1", port)):
        assert f"Порт {port} занят" in background("start", code=1, NEXUS_PORT=str(port))


def test_wsl_keeps_a_process_on_the_windows_side(background, tmp_path):
    """Without one, Windows ends the whole distribution with its last window."""
    (tmp_path / "bin").mkdir()
    calls = tmp_path / "calls"
    windows = tmp_path / "bin" / "powershell.exe"
    # Stands in for PowerShell and wsl.exe: it runs the program after --exec without the environment of this terminal.
    windows.write_text(f"""#!{sys.executable}
import re, subprocess, sys
command = sys.argv[-1]
open({str(calls)!r}, "a").write(command + "\\n")
if command.startswith("Start-Process") and "wsl.exe" in command:
    program = re.search(r"--exec (\\S+)'", command)[1]
    subprocess.Popen([program], env={{}}, cwd="/", start_new_session=True)
""")
    windows.chmod(0o755)
    env = {"WSL_DISTRO_NAME": "Ubuntu-24.04", "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}"}
    started = background("start", **env)
    assert answers(started) and "только пока" not in started
    background("open", **env)
    ran, opened = calls.read_text().splitlines()
    assert "-WindowStyle Hidden wsl.exe -ArgumentList '-d Ubuntu-24.04 -u " in ran
    assert opened.startswith("Start-Process 'http://localhost:") and "#token=" in opened
    background("stop")
    assert "свёрнутое окно" in background("autostart on", **env)
    background("autostart off", **env)
    added, removed = calls.read_text().splitlines()[2:]
    assert "$link.Arguments = '-d Ubuntu-24.04 -u " in added and "Remove-Item" in removed
    windows.write_text("#!/bin/sh\nexit 1\n")
    assert "Windows не дал" in background("autostart on", code=1, **env)
    started = background("start", **env)
    assert answers(started) and "только пока открыто" in started  # it works all the same, and says what follows


def test_linux_starts_it_with_a_service(background, tmp_path):
    (tmp_path / "bin").mkdir()
    systemctl = tmp_path / "bin" / "systemctl"
    systemctl.write_text(f'#!/bin/sh\necho "$@" >> {tmp_path}/calls\n')
    systemctl.chmod(0o755)
    env = {"HOME": str(tmp_path), "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}"}
    background("autostart on", **env)
    unit = tmp_path / ".config" / "systemd" / "user" / "nexus.service"
    assert "KillMode=process" in unit.read_text()  # or a restart of NEXUS would take the agents down
    assert f'ExecStart="{tmp_path / "home" / "serve.sh"}"' in unit.read_text()
    background("autostart off", **env)
    assert not unit.exists()
    assert (tmp_path / "calls").read_text() == "--user enable nexus.service\n--user disable nexus.service\n"
    background("autostart maybe", code=2)


def test_health_checks_survive_a_database_that_is_away(tmp_path, database_url, monkeypatch):
    lab = Lab(tmp_path / "home", database_url)
    lab.agent("solo")
    daemon = Daemon(lab.nexus)
    monkeypatch.setattr("nexus.daemon.PROBE_INTERVAL", 0.05)
    read, failures = lab.store.read, iter([1, 1])

    def flaky():
        if threading.current_thread() is thread and next(failures, None):
            raise OperationalError("SELECT 1", {}, Exception("the server closed the connection"))
        return read()

    monkeypatch.setattr(lab.store, "read", flaky)
    thread = threading.Thread(target=daemon._probe)
    thread.start()
    deadline = time.monotonic() + 10
    while lab.rows(db.agents)[0]["probed_at"] is None and time.monotonic() < deadline:
        time.sleep(0.02)
    daemon.stopping.set()
    thread.join(10)
    assert lab.rows(db.agents)[0]["health"] == "ready"


def test_isolation_is_only_off_when_it_was_asked_for(monkeypatch):
    monkeypatch.setattr(isolation, "works", lambda: (True, ""))
    assert [isolation.enabled(mode) for mode in ("auto", "bwrap", "none")] == [True, True, False]
