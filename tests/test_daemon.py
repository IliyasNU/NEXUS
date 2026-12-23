"""`nexus serve` as a process: starting, refusing to start, and stopping."""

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
