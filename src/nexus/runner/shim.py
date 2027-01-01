"""Detached supervisor for one process (ADR 0003).

Started as `python -I shim.py RUN_DIR`. It uses only the standard library, so that a broken
NEXUS installation or an upgrade cannot take running agents down.

Order matters here:
1. take `alive.lock`, 2. create `claim`, 3. run, 4. kill every descendant, 5. write `exit.json`.
So "claimed, not alive, no exit.json" can only mean that the supervisor died.
"""

from __future__ import annotations

import contextlib
import ctypes
import errno
import fcntl
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

MARKER = "NEXUS_RUN_ID"
PR_SET_PDEATHSIG = 1
PR_SET_CHILD_SUBREAPER = 36
POLL = 0.1


def write_json(path: Path, value: Any) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except OSError:
        os.unlink(tmp)
        raise


def marked_processes(run_id: str) -> list[int]:
    """Processes that inherited this run's marker, whatever their parent or session is."""
    needle = f"{MARKER}={run_id}".encode()
    found = []
    for entry in os.listdir("/proc"):
        if entry.isdigit() and int(entry) != os.getpid():
            try:
                environ = Path("/proc", entry, "environ").read_bytes()
            except OSError:
                continue
            if needle in environ.split(b"\0"):
                found.append(int(entry))
    return found


def child_processes() -> list[int]:
    try:
        return [int(p) for p in Path(f"/proc/self/task/{os.getpid()}/children").read_text().split()]
    except OSError:
        return []


def reap() -> None:
    with contextlib.suppress(ChildProcessError):
        while os.waitpid(-1, os.WNOHANG)[0]:
            pass


def kill_strays(run_id: str, timeout: float = 5.0) -> int:
    """Kill everything the run left behind. Returns how many processes were found."""
    seen: set[int] = set()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        strays = set(marked_processes(run_id)) | set(child_processes())
        strays = {pid for pid in strays if not _is_zombie(pid)}
        if not strays:
            break
        seen |= strays
        for pid in strays:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGKILL)
        time.sleep(0.02)
        reap()
    return len(seen)


def _is_zombie(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z"
    except (OSError, IndexError):
        return True


class Supervisor:
    def __init__(self, run_dir: Path) -> None:
        self.dir = run_dir
        self.spec: dict[str, Any] = {}
        self.terminated = False
        self.started = time.time()
        self.begun = time.monotonic()  # for limits: the time of day jumps ahead when the computer has slept

    def acquire(self) -> bool:
        """Become the only supervisor this run directory will ever have."""
        self.lock = open(self.dir / "alive.lock", "w")  # noqa: SIM115  held until the process ends
        for _ in range(50):  # the daemon probes this lock for a moment at a time
            try:
                fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(0.02)
        else:
            return False
        try:
            fd = os.open(self.dir / "claim", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            return False
        with os.fdopen(fd, "w") as handle:
            json.dump({"pid": os.getpid(), "at": time.time()}, handle)
        return True

    def run(self) -> None:
        self.spec = json.loads((self.dir / "spec.json").read_text(encoding="utf-8"))
        ctypes.CDLL(None, use_errno=True).prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0)
        signal.signal(signal.SIGTERM, self._on_term)
        signal.signal(signal.SIGINT, self._on_term)
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        result: dict[str, Any] = {"exit_code": None, "signal": None, "reason": "exited", "detail": ""}
        try:
            for command in self.spec.get("setup", []):
                code = self._run_one(command, "setup.log", "setup.log", result)
                if result["reason"] == "exited" and code != 0:
                    if not self.spec.get("setup_required", True):
                        break
                    result.update(reason="setup_failed", detail=f"{command} exited with {code}")
                if result["reason"] != "exited":
                    break
            if result["reason"] == "exited" and (self.dir / "cancel.json").exists():
                result.update(reason="cancelled")  # asked to stop before it began
            if result["reason"] == "exited":
                self._run_one(self.spec["argv"], "stdout.log", "stderr.log", result)
        except OSError as error:
            result.update(reason="spawn_failed", detail=str(error))
        result["strays"] = kill_strays(self.spec["run_id"])
        result.update(started_at=self.started, finished_at=time.time())
        while True:
            try:
                return write_json(self.dir / "exit.json", result)
            except OSError as error:
                if error.errno not in (errno.ENOSPC, errno.EDQUOT):
                    raise
                time.sleep(5)  # without this file, work that is done would count as lost and be done again

    def _on_term(self, *_: Any) -> None:
        self.terminated = True

    def _run_one(self, argv: list[str], out: str, err: str, result: dict[str, Any]) -> int | None:
        stdin_file = self.dir / "stdin.txt"
        parent = os.getpid()

        def in_child() -> None:
            ctypes.CDLL(None).prctl(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0)
            if os.getppid() != parent:  # the supervisor died between fork and prctl
                os._exit(1)

        with (
            open(self.dir / out, "ab") as stdout,
            open(self.dir / err, "ab") as stderr,
            open(stdin_file if stdin_file.exists() else os.devnull, "rb") as stdin,
        ):
            child = subprocess.Popen(
                argv,
                cwd=self.spec["cwd"],
                env={**self.spec["env"], MARKER: self.spec["run_id"]},
                stdin=stdin,
                stdout=stdout,
                stderr=stderr,
                start_new_session=True,
                preexec_fn=in_child,
            )
        reason, detail = self._wait(child, [self.dir / out, self.dir / err])
        code = child.returncode
        result.update(
            exit_code=code if code is not None and code >= 0 else None,
            signal=-code if code is not None and code < 0 else None,
            reason=reason,
            detail=detail,
        )
        return code

    def _wait(self, child: subprocess.Popen[bytes], logs: list[Path]) -> tuple[str, str]:
        logs = list(dict.fromkeys(logs))
        limit = self.spec.get("timeout") or float("inf")
        idle_limit = self.spec.get("idle_timeout") or float("inf")
        size_limit = self.spec.get("max_output_bytes") or float("inf")
        size, last_output = 0, time.monotonic()
        while True:
            try:
                child.wait(POLL)
                return "exited", ""
            except subprocess.TimeoutExpired:
                pass
            now = time.monotonic()
            written = 0
            for log in logs:
                with contextlib.suppress(OSError):
                    written += log.stat().st_size
            if written != size:
                size, last_output = written, now
            cancel = self.dir / "cancel.json"
            if cancel.exists():
                stop = "cancelled", json.loads(cancel.read_text()).get("reason", "")
            elif self.terminated:
                stop = "supervisor_terminated", "the supervisor received a termination signal"
            elif now - self.begun > limit:
                stop = "timeout", f"no result within {limit:.0f} s"
            elif now - last_output > idle_limit:
                stop = "idle_timeout", f"no output for {idle_limit:.0f} s"
            elif size > size_limit:
                stop = "output_limit", f"more than {size_limit} bytes of output"
            else:
                continue
            self._stop(child)
            return stop

    def _stop(self, child: subprocess.Popen[bytes]) -> None:
        """Ask first, so the CLI can end its turn; then stop asking."""
        first = getattr(signal, self.spec.get("stop_signal", "SIGTERM"))
        for sig, patience in ((first, self.spec.get("grace", 10.0)), (signal.SIGKILL, 5.0)):
            with contextlib.suppress(ProcessLookupError):
                os.killpg(child.pid, sig)
            with contextlib.suppress(subprocess.TimeoutExpired):
                child.wait(patience)
                return


def main() -> int:
    supervisor = Supervisor(Path(sys.argv[1]))
    if not supervisor.acquire():
        return 3
    supervisor.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
