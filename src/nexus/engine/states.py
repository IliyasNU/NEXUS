"""The state machines of tasks and objectives, in one place."""

from __future__ import annotations

from typing import Any

from .. import db
from ..db import Row, Tx
from ..util import Conflict, new_id, now

TASK_FLOW: dict[str, set[str]] = {
    "draft": {"pending", "cancelled"},
    "pending": {"ready", "cancelled"},
    "ready": {"running", "blocked", "cancelled"},
    "running": {"verifying", "reviewing", "integrating", "ready", "blocked", "cancelled"},
    "verifying": {"reviewing", "integrating", "ready", "blocked", "cancelled"},
    "reviewing": {"integrating", "ready", "blocked", "cancelled"},
    "integrating": {"done", "ready", "blocked", "cancelled"},
    "blocked": {"ready", "cancelled"},
    "done": set(),
    "cancelled": set(),
}
OBJECTIVE_FLOW: dict[str, set[str]] = {
    "planning": {"plan_review", "active", "blocked", "cancelled"},
    "plan_review": {"active", "planning", "cancelled"},
    "active": {"verifying", "acceptance", "blocked", "cancelled"},
    "verifying": {"active", "acceptance", "blocked", "cancelled"},
    "acceptance": {"accepted", "active", "cancelled"},
    "blocked": {"planning", "active", "verifying", "cancelled"},
    "accepted": set(),
    "cancelled": set(),
}
TASK_FINAL = ("done", "cancelled")
OBJECTIVE_FINAL = ("accepted", "cancelled")


def refs(tx: Tx, *, task: Row | None = None, objective: Row | None = None) -> dict[str, Any]:
    """Event references for a task or an objective."""
    objective = objective or tx.get(db.objectives, task["objective_id"] if task else None)
    return {
        "project_id": objective["project_id"],
        "objective_id": objective["id"],
        **({"task_id": task["id"]} if task else {}),
    }


def move_task(tx: Tx, task: Row, state: str, *, actor: str = "nexus", note: Any = None, **values: Any) -> None:
    current = tx.get(db.tasks, task["id"])["state"]
    if state not in TASK_FLOW[current]:
        raise Conflict(
            "Task {task} is {state} and cannot become {wanted}", task=task["key"], state=current, wanted=state
        )
    if state in TASK_FINAL:
        values["finished_at"] = now()
    tx.update(db.tasks, task["id"], state=state, note=note, **values)
    tx.event("task.state", actor=actor, **refs(tx, task=task), old=current, new=state, note=note)


def move_objective(
    tx: Tx, objective: Row, state: str, *, actor: str = "nexus", note: Any = None, **values: Any
) -> None:
    current = tx.get(db.objectives, objective["id"])["state"]
    if state not in OBJECTIVE_FLOW[current]:
        raise Conflict("The objective is {state} and cannot become {wanted}", state=current, wanted=state)
    tx.update(db.objectives, objective["id"], state=state, note=note, **values)
    tx.event("objective.state", actor=actor, **refs(tx, objective=objective), old=current, new=state)


def request_approval(tx: Tx, kind: str, subject: str, title: str, detail: dict[str, Any], **references: Any) -> None:
    """Ask the human once. An identical pending request is left alone."""
    a = db.approvals.c
    if tx.find(db.approvals, a.kind == kind, a.subject == subject, a.state == "pending"):
        return
    row = tx.insert(
        db.approvals,
        id=new_id("apr"),
        kind=kind,
        subject=subject,
        title=title,
        detail=detail,
        state="pending",
        created_at=now(),
        **references,
    )
    tx.event("approval.requested", **references, approval_id=row["id"], kind=kind, title=title)


def planning_answer(tx: Tx, objective_id: str) -> Row | None:
    """The user's latest answer that sent an objective back to its planner: another try, or another plan."""
    a = db.approvals.c
    again = ((a.kind == "blocked") & (a.state == "approved")) | ((a.kind == "plan") & (a.state == "rejected"))
    found = tx.find(
        db.approvals, a.subject == f"objective:{objective_id}", again, order=a.decided_at.desc(), limit=1
    )  # fmt: skip
    return found[0] if found else None


def withdraw_approvals(tx: Tx, *subjects: str) -> None:
    a = db.approvals.c
    for row in tx.find(db.approvals, a.subject.in_(subjects), a.state == "pending"):
        tx.update(db.approvals, row["id"], state="withdrawn", decided_at=now(), decided_by="nexus")
