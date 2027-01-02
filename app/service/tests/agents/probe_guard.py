"""Windows containment and budgets for the one-off experiment. No CLI invocation here."""

import ctypes as c
import json
import os
import subprocess
import sys
from ctypes import wintypes as w
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from time import monotonic, sleep
from uuid import uuid4

SECONDS = 300
MAX_MESSAGES = 4
BILLING_ENV = frozenset(
    """
ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN CLAUDE_CODE_USE_BEDROCK CLAUDE_CODE_USE_VERTEX CLAUDE_CODE_USE_FOUNDRY
OPENAI_API_KEY CODEX_API_KEY AZURE_OPENAI_API_KEY
GEMINI_API_KEY GOOGLE_API_KEY GOOGLE_GENAI_USE_VERTEXAI GOOGLE_GENAI_USE_ENTERPRISE GOOGLE_APPLICATION_CREDENTIALS
AGY_ADC_AUTH
""".split()
)
ALLOWED = set(
    """
SYSTEMROOT WINDIR SYSTEMDRIVE COMSPEC PATH PATHEXT USERPROFILE HOMEDRIVE HOMEPATH
APPDATA LOCALAPPDATA PROGRAMFILES PROGRAMFILES(X86) PROGRAMW6432 TEMP TMP
""".split()
)


def clean():
    return {k: os.environ[k] for k in ALLOWED - BILLING_ENV if k in os.environ}


class Halt(Exception):
    """Use only constant, public reason codes."""


def require(condition, reason):
    if not condition:
        raise Halt(reason)


class Budget:
    def __init__(self):
        self.count = 0
        self.deadline = monotonic() + SECONDS

    def charge(self):
        require(monotonic() < self.deadline, "timeout")
        require(self.count < MAX_MESSAGES, "message_cap")
        self.count += 1


kernel = c.WinDLL("kernel32", use_last_error=True)


def api(name, result, *args):
    fun = getattr(kernel, name)
    fun.argtypes = args
    fun.restype = result
    return fun


create = api("CreateJobObjectW", w.HANDLE, w.LPVOID, w.LPCWSTR)
configure = api("SetInformationJobObject", w.BOOL, w.HANDLE, c.c_int, w.LPVOID, w.DWORD)
query = api("QueryInformationJobObject", w.BOOL, w.HANDLE, c.c_int, w.LPVOID, w.DWORD, w.LPVOID)
assign = api("AssignProcessToJobObject", w.BOOL, w.HANDLE, w.HANDLE)
terminate = api("TerminateJobObject", w.BOOL, w.HANDLE, w.UINT)
close = api("CloseHandle", w.BOOL, w.HANDLE)
open_job = api("OpenJobObjectW", w.HANDLE, w.DWORD, w.BOOL, w.LPCWSTR)
in_job = api("IsProcessInJob", w.BOOL, w.HANDLE, w.HANDLE, w.LPVOID)


def gated():
    name = sys.stdin.buffer.readline(128).decode("ascii").strip()
    require(name.startswith("Local\\NEXUS2-agent-"), "no_gate")
    job = open_job(4, False, name)  # JOB_OBJECT_QUERY
    require(job, "no_job")
    try:
        contained = w.BOOL()
        require(in_job(-1, job, c.byref(contained)) and contained.value, "outside_job")
    finally:
        close(job)


class Limits(c.Structure):
    _fields_ = [
        ("process_time", c.c_longlong),
        ("job_time", c.c_longlong),
        ("flags", w.DWORD),
        ("min_working", c.c_size_t),
        ("max_working", c.c_size_t),
        ("active", w.DWORD),
        ("affinity", c.c_size_t),
        ("priority", w.DWORD),
        ("scheduling", w.DWORD),
        ("io", c.c_ulonglong * 6),
        ("memory", c.c_size_t * 4),
    ]


class Pids(c.Structure):
    _fields_ = [("assigned", w.DWORD), ("count", w.DWORD), ("pids", c.c_size_t * 1024)]


def members(job, worker):
    entry = Pids()
    require(query(job, 3, c.byref(entry), c.sizeof(entry), None), "job_query")
    return set(entry.pids[: entry.count]) - {worker.pid}


def stop(job, worker):
    # Track processes at stop, including ones that outlive their parent. Never export PIDs.
    before = members(job, worker)
    start = monotonic()
    require(terminate(job, 1), "job_stop")
    alive = members(job, worker)
    remaining = len(alive)
    lifetimes = []
    prior = before | alive
    while True:
        elapsed = monotonic() - start
        lifetimes.extend([round(elapsed, 4)] * len(prior - alive))
        if not alive or elapsed >= 5:
            break
        prior = alive
        sleep(0.01)
        alive = members(job, worker)
    return dict(
        at_stop=len(before),
        immediately_after=remaining,
        still_alive=len(alive),
        exit_seconds_upper_bounds=sorted(lifetimes),
        observed_seconds=round(elapsed, 4),
    )


def supervise(command, cwd, *, seconds=SECONDS, offline=False):
    """The worker cannot start a CLI before the parent assigns it and opens its stdin gate."""
    deadline = monotonic() + min(seconds, SECONDS)
    name = "Local\\NEXUS2-agent-" + uuid4().hex
    job = create(None, name)
    require(job, "job_create")
    result = {"status": "worker_exit"}
    try:
        limits = Limits()
        limits.flags = 0x2000  # KILL_ON_JOB_CLOSE, neither breakaway flag
        require(configure(job, 9, c.byref(limits), c.sizeof(limits)), "job_config")
        env = clean()
        if offline:
            for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
                env[key] = os.environ[key]
        with subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            cwd=cwd,
            env=env,
            creationflags=subprocess.DETACHED_PROCESS,
        ) as worker:
            try:
                require(assign(job, int(worker._handle)), "job_assign")
                updates = Queue()

                def read():
                    for line in worker.stdout:
                        updates.put(line)
                    updates.put(None)

                reader = Thread(target=read, daemon=True)
                reader.start()
                worker.stdin.write(name.encode("ascii") + b"\n")
                worker.stdin.flush()
                try:
                    while True:
                        left = deadline - monotonic()
                        if left <= 0:
                            raise Empty
                        line = updates.get(timeout=left)
                        if line is None:
                            result["status"] = "worker_exit"
                            break
                        result = json.loads(line)
                        if result["status"] != "running":
                            break
                except Empty:
                    result["status"] = "timeout"
                result["processes"] = stop(job, worker)
                if result["processes"]["still_alive"]:
                    result["status"] = "cleanup_failed"
                reader.join(timeout=1)
            finally:
                if worker.poll() is None:
                    worker.kill()
    finally:
        close(job)
    return result


def isolated(script, *args):
    return [getattr(sys, "_base_executable", sys.executable), "-I", "-S", "-B", str(Path(script).resolve()), *args]
