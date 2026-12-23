"""Crash injection for recovery tests.

`fault("name")` marks a point between two durable effects. It does nothing unless the
environment names that point, in which case the process dies as if by SIGKILL: no cleanup,
no `finally`. The recovery tests visit every registered point.
"""

from __future__ import annotations

import os
import signal

POINTS = (
    "launch.recorded",
    "launch.workspace_ready",
    "launch.spawned",
    "ingest.committed",
    "checkpoint.committed",
    "finish.checkpointed",
    "finish.recorded",
    "integrate.ref_updated",
    "integrate.recorded",
    "accept.published",
    "lease.expired",
)


def fault(name: str) -> None:
    assert name in POINTS, name
    if os.environ.get("NEXUS_FAULT") == name:
        os.kill(os.getpid(), signal.SIGKILL)
