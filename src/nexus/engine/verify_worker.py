"""Runs acceptance checks on a clean export of one commit. A process of its own (ADR 0005).

Usage: python verify_worker.py JOB.json
Exit code 0 means that a verdict was written, not that the checks passed.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from nexus.git import Hub
from nexus.util import clip, write_json

OUTPUT_LIMIT = 20_000


def execute(command: str, job: dict[str, Any], timeout: float) -> dict[str, Any]:
    started = time.monotonic()
    timed_out = False
    with tempfile.TemporaryFile() as output:
        process = subprocess.Popen(
            [*job["wrap"], "/bin/bash", "-c", command],
            cwd=job["tree"],
            env=job["env"],
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            process.wait(timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)  # also anything the check left in the background
        process.wait()
        size = output.seek(0, os.SEEK_END)
        output.seek(max(0, size - OUTPUT_LIMIT))
        text = output.read().decode("utf-8", errors="replace").replace(job["tree"], ".")
    if timed_out:
        text += f"\n[stopped after {timeout:.0f} s]"
    return {
        "run": command,
        "passed": process.returncode == 0 and not timed_out,
        "exit_code": process.returncode,
        "timed_out": timed_out,
        "seconds": round(time.monotonic() - started, 2),
        "output": clip(text, OUTPUT_LIMIT, tail=True),
    }


def main() -> None:
    job: dict[str, Any] = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    tree = Path(job["tree"])
    hub = Hub(Path(job["hub"]))
    hub.export(job["commit"], tree)
    for name, digest in job["protected"].items():
        # The originals win over whatever the repository contains under the same path.
        content = Path(job["assets"], name).read_bytes()
        if hashlib.sha256(content).hexdigest() != digest:
            sys.exit(f"The protected check file {name} was modified inside the NEXUS home")
        target = tree / name
        if target.is_symlink() or target.is_file():
            target.unlink()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    results = []
    for command in job["setup"]:
        outcome = execute(command, job, 900)
        if not outcome["passed"]:
            results.append({"id": "setup", **outcome})
            break
    if not results:
        for check in job["checks"]:
            print(f"check {check['id']}: {check['run']}", flush=True)
            results.append({"id": check["id"], **execute(check["run"], job, check["timeout"])})
            print(f"check {check['id']}: {'passed' if results[-1]['passed'] else 'FAILED'}", flush=True)
    write_json(Path(job["result"]), {"commit": job["commit"], "tree": hub.tree_of(job["commit"]), "results": results})
    shutil.rmtree(tree, ignore_errors=True)


if __name__ == "__main__":
    main()
