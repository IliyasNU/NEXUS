"""Crash injection for the recovery tests, as in NEXUS 1.

`fault("name")` marks a point between two durable effects. It does nothing unless NEXUS2_FAULT names the point: then
the process is gone at once, without cleanup. `NEXUS2_FAULT=name:3` dies at the third visit. A new durable effect needs
a point here; tests/core/test_recovery.py visits every one.
"""

from __future__ import annotations

import os

POINTS = (
    "message.recorded",  # the user's message is in the journal, nobody has looked at it yet
    "turn.claimed",  # a turn is open for the message, there may be no session
    "run.recorded",  # the session is in the database, the program has not been started
    "run.opened",  # the program runs, it has not got the message
    "send.marked",  # the message is about to be passed on
    "send.returned",  # it was passed on, the journal does not know yet
    "send.recorded",
    "ingest.before",  # an event was received but not stored
    "ingest.recorded",
    "finish.recorded",  # the turn is over, the next message has not been looked at
    "stop.recorded",  # the user wants to stop, the program does not know yet
)
EXIT_CODE = 86
_visits: dict[str, int] = {}


def fault(name: str) -> None:
    assert name in POINTS, name
    wanted, _, visit = os.environ.get("NEXUS2_FAULT", "").partition(":")
    if wanted == name:
        _visits[name] = _visits.get(name, 0) + 1
        if _visits[name] >= int(visit or 1):
            os._exit(EXIT_CODE)
