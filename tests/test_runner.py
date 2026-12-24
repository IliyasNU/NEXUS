"""The supervisor: exactly one launch, no survivors, a truthful exit record."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from nexus.runner.rundir import RunDir, Spec
from nexus.runner.shim import Supervisor, marked_processes


def wait_for(condition, timeout: float = 15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if value := condition():
            return value
        time.sleep(0.02)
    raise AssertionError("timed out")


@pytest.fixture
def make(tmp_path: Path):
    count = 0

    def build(code: str, stdin: str | None = None, **options) -> tuple[RunDir, str]:
        nonlocal count
        count += 1
        run_id = f"run_test{os.getpid()}_{count}"
        run = RunDir(tmp_path / run_id)
        env = {"PATH": os.environ["PATH"], "OUT": str(tmp_path / "out")}
        run.prepare(Spec(run_id, [sys.executable, "-u", "-c", code], str(tmp_path), env, **options), stdin)
        return run, run_id

    return build


def test_records_output_and_exit_code(make):
    run, _ = make("import sys; print(sys.stdin.read()); sys.exit(7)", stdin="hello")
    run.launch()
    result = wait_for(run.result)
    assert (result["reason"], result["exit_code"]) == ("exited", 7)
    assert run.read_lines("stdout", 0, final=True)[0] == ["hello"]


def test_only_one_of_many_launches_runs(make, tmp_path):
    run, _ = make("import os,time; open(os.environ['OUT'],'a').write('x'); time.sleep(.3)")
    for _ in range(8):
        run.launch()
    wait_for(run.result)
    time.sleep(0.3)
    assert (tmp_path / "out").read_text() == "x"


def test_alive_follows_the_supervisor(make):
    run, _ = make("import time; time.sleep(30)")
    assert not run.alive()
    run.launch()
    assert run.wait_claimed()
    assert run.alive() and run.result() is None
    run.request_stop("test")
    result = wait_for(run.result)
    assert (result["reason"], result["detail"]) == ("cancelled", "test")
    wait_for(lambda: not run.alive())


def test_stop_escalates_when_the_process_ignores_the_signal(make):
    run, _ = make(
        "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('up'); time.sleep(60)", grace=0.3
    )
    run.launch()
    wait_for(lambda: run.read_lines("stdout", 0, False)[0])
    run.request_stop("test")
    assert wait_for(run.result)["signal"] == signal.SIGKILL


# A process that left the session, dropped its parent and even cleaned its environment.
ESCAPE = """
import os, subprocess, sys
subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True)
subprocess.Popen(['env', '-i', sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True)
print('done')
"""


def test_no_descendant_outlives_the_exit_record(make):
    run, run_id = make(ESCAPE)
    run.launch()
    result = wait_for(run.result)
    assert result["reason"] == "exited" and result["strays"] == 2
    assert marked_processes(run_id) == []


def test_killed_supervisor_is_detected_and_cleaned_up(make):
    run, run_id = make(ESCAPE + "import time; time.sleep(60)")
    run.launch()
    wait_for(lambda: run.read_lines("stdout", 0, False)[0])
    supervisor = __import__("json").loads((run.path / "claim").read_text())["pid"]
    os.kill(supervisor, signal.SIGKILL)
    wait_for(lambda: not run.alive())
    assert run.result() is None  # it could not report, and nothing pretends that it did
    run.kill_leftovers(run_id)
    assert marked_processes(run_id) == []


def test_timeouts(make):
    slow, _ = make("import time\nwhile True: print('.'); time.sleep(.05)", timeout=0.5, grace=0.2)
    silent, _ = make("import time; time.sleep(60)", idle_timeout=0.5, grace=0.2)
    slow.launch()
    silent.launch()
    assert wait_for(slow.result)["reason"] == "timeout"
    assert wait_for(silent.result)["reason"] == "idle_timeout"


def test_a_computer_that_has_slept_is_no_reason_to_stop(tmp_path, monkeypatch):
    """The time of day jumps ahead then. The agent was neither slow nor silent, it could not run."""
    supervisor = Supervisor(tmp_path)
    supervisor.spec = {"run_id": "run_sleep", "cwd": str(tmp_path), "env": {}, "timeout": 60, "idle_timeout": 30}
    awake = time.time
    monkeypatch.setattr(time, "time", lambda: awake() + 7200)
    result: dict = {}
    supervisor._run_one([sys.executable, "-c", "import time; time.sleep(1)"], "out", "err", result)
    assert (result["reason"], result["exit_code"]) == ("exited", 0)


def test_a_full_disk_does_not_turn_finished_work_into_lost_work(make):
    run, _ = make("print('done')")
    full = """
import errno, os, time
from nexus.runner import shim
attempts, write = iter("12"), os.fsync
def fsync(file):
    if next(attempts, None):
        raise OSError(errno.ENOSPC, "No space left on device")
    write(file)
os.fsync, time.sleep = fsync, lambda seconds: None
shim.main()
"""
    subprocess.run([sys.executable, "-c", full, str(run.path)], check=True, timeout=30)
    assert (run.result()["reason"], run.result()["exit_code"]) == ("exited", 0)
    assert not list(run.path.glob(".exit.json*"))


def test_setup_failure_prevents_the_main_command(make, tmp_path):
    run, _ = make("import os; open(os.environ['OUT'],'w')", setup=[[sys.executable, "-c", "raise SystemExit(4)"]])
    run.launch()
    result = wait_for(run.result)
    assert result["reason"] == "setup_failed" and "exited with 4" in result["detail"]
    assert not (tmp_path / "out").exists()


def test_missing_program_is_reported(tmp_path):
    run = RunDir(tmp_path / "r")
    run.prepare(Spec("run_missing", ["/does/not/exist"], str(tmp_path), {}))
    run.launch()
    assert wait_for(run.result)["reason"] == "spawn_failed"


def test_partial_lines_are_held_back_until_final(tmp_path):
    run = RunDir(tmp_path)
    run.stdout.write_text("one\ntw")
    lines, offset = run.read_lines("stdout", 0, final=False)
    assert (lines, offset) == (["one"], 4)
    assert run.read_lines("stdout", offset, final=True) == (["tw"], 6)


def test_only_newlines_separate_output_lines(tmp_path):
    """JSON may contain characters that str.splitlines() would treat as line ends."""
    run = RunDir(tmp_path)
    run.stdout.write_text('{"text": "a\u2028b\x85c"}\r\n{"n": 2}\n{"part', encoding="utf-8", newline="")
    lines, offset = run.read_lines("stdout", 0, final=False)
    assert lines == ['{"text": "a\u2028b\x85c"}', '{"n": 2}']
    assert run.read_lines("stdout", offset, final=False) == ([], offset)
    assert run.read_lines("stdout", offset, final=True)[0] == ['{"part']
