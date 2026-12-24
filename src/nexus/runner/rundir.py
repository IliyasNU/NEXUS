"""The daemon's side of a run directory: write the spec, launch, observe, stop."""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from contextlib import suppress
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from ..util import read_json, write_atomic, write_json
from . import shim


@dataclass
class Spec:
    run_id: str
    argv: list[str]
    cwd: str
    env: dict[str, str]
    setup: list[list[str]] = field(default_factory=list)
    setup_required: bool = True
    """Whether a setup command that fails ends the run."""
    timeout: float | None = None
    idle_timeout: float | None = None
    grace: float = 10.0
    stop_signal: str = "SIGTERM"
    max_output_bytes: int = 256 * 1024 * 1024


class RunDir:
    def __init__(self, path: Path) -> None:
        self.path = path

    @property
    def stdout(self) -> Path:
        return self.path / "stdout.log"

    @property
    def stderr(self) -> Path:
        return self.path / "stderr.log"

    def prepare(self, spec: Spec, stdin: str | None = None) -> None:
        self.path.mkdir(parents=True, exist_ok=True, mode=0o700)
        if stdin is not None:
            write_atomic(self.path / "stdin.txt", stdin)
        write_json(self.path / "spec.json", asdict(spec))

    def launch(self) -> None:
        """Start the supervisor. Calling this twice is harmless: the claim admits only one."""
        with open(self.path / "shim.log", "ab") as log:
            process = subprocess.Popen(
                [sys.executable, "-I", shim.__file__, str(self.path)],
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                start_new_session=True,
                cwd="/",
                env={"PATH": os.environ.get("PATH", os.defpath)},
            )
        _children.append(process)

    def claimed(self) -> bool:
        return (self.path / "claim").exists()

    def wait_claimed(self, timeout: float = 10.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.claimed():
                return True
            time.sleep(0.01)
        return False

    def alive(self) -> bool:
        """Whether the supervisor is running. The kernel drops its lock on any kind of death."""
        try:
            with open(self.path / "alive.lock", "rb") as lock:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
                return False
        except FileNotFoundError:
            return False
        except BlockingIOError:
            return True

    def result(self) -> dict[str, Any] | None:
        return read_json(self.path / "exit.json")

    def request_stop(self, reason: str) -> None:
        if not (self.path / "cancel.json").exists():
            write_json(self.path / "cancel.json", {"reason": reason})

    def kill_leftovers(self, run_id: str) -> int:
        """For a run whose supervisor died: make sure nothing of it is still running."""
        count = 0
        for _ in range(100):
            pids = [pid for pid in shim.marked_processes(run_id) if not shim._is_zombie(pid)]
            if not pids:
                break
            count = max(count, len(pids))
            for pid in pids:
                with suppress(ProcessLookupError, PermissionError):
                    os.kill(pid, signal.SIGKILL)
            time.sleep(0.02)
        return count

    def read_lines(self, stream: str, offset: int, final: bool, limit: int = 4 * 1024 * 1024) -> tuple[list[str], int]:
        """Complete lines after `offset`. An unfinished last line is returned only if `final`."""
        path = self.path / f"{stream}.log"
        try:
            with open(path, "rb") as handle:
                handle.seek(offset)
                data = handle.read(limit)
        except FileNotFoundError:
            return [], offset
        end = data.rfind(b"\n") + 1
        if end == 0 and len(data) == limit:
            end = len(data)  # one absurdly long line: take it in pieces instead of stalling
        if final and len(data) < limit:
            end = len(data)
        # Not splitlines(): JSON strings may contain U+2028 and other characters it treats as line ends.
        lines = data[:end].decode("utf-8", errors="replace").removesuffix("\n").split("\n") if end else []
        return [line.removesuffix("\r") for line in lines], offset + end

    def remove(self) -> None:
        shutil.rmtree(self.path, ignore_errors=True)


_children: list[subprocess.Popen[bytes]] = []


def reap_children() -> None:
    """Collect finished supervisors so they do not stay as zombies of the daemon."""
    for child in _children[:]:  # others may be added meanwhile
        if child.poll() is not None:
            _children.remove(child)


def spec_of(path: Path) -> dict[str, Any]:
    return json.loads((path / "spec.json").read_text(encoding="utf-8"))
