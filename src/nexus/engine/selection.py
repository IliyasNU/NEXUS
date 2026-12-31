"""Which agent gets a task, and why.

Hard rules exclude an agent. Among the rest, the user's priority decides first, then a score.
The full evaluation is stored with the run, so "why this agent?" always has an answer.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import asdict, dataclass
from typing import Any

from sqlalchemy import select

from .. import db
from ..agents.registry import adapter_for
from ..config import Config
from ..db import Row, Tx
from ..util import age_seconds, now

NEUTRAL = 0.5  # stands in for what is not known


@dataclass
class Candidate:
    agent_id: str
    eligible: bool = True
    reason: str = ""  # a code; the dashboard translates it
    until: str | None = None
    score: float = 0.0
    # What the score is made of. None is unknown, and is shown as unknown.
    passed: int = 0
    tried: int = 0
    headroom: float | None = None
    skills: float | None = None
    other_provider: bool = False
    demoted: bool = False
    priority: int = 0


@dataclass
class Decision:
    agent: Row | None
    candidates: list[Candidate]

    def report(self) -> list[dict[str, Any]]:
        return [asdict(c) for c in self.candidates]

    def waiting_note(self) -> dict[str, Any]:
        """Why nobody was chosen, in terms the user can act on."""
        reasons = {c.reason for c in self.candidates}
        resets = [c.until for c in self.candidates if c.until]
        for code in ("busy", "quota", "needs_authorization", "unavailable", "author"):
            if code in reasons:
                return {"code": code, **({"until": min(resets)} if code == "quota" and resets else {})}
        return {"code": "no_agent"}


def authors(tx: Tx, task_id: str) -> set[str]:
    """Everyone who has worked on the task, even without leaving a change."""
    r = db.runs.c
    return set(tx.connection.execute(select(r.agent_id).where(r.task_id == task_id, r.kind == "work")).scalars())


STALE_AFTER = 3600.0


def live_windows(pool: Row) -> list[dict[str, Any]]:
    """Reported windows that have not reset since. Without a reset time a report expires after an hour."""
    current = now()
    fresh = bool(pool["observed_at"]) and age_seconds(pool["observed_at"]) < STALE_AFTER
    return [
        w for w in pool["windows"]
        if w.get("used") is not None and (w["resets_at"] > current if w.get("resets_at") else fresh)
    ]  # fmt: skip


def utilisation(pool: Row) -> float | None:
    """Highest reported use of any current window. None if nothing is known."""
    return max((w["used"] for w in live_windows(pool)), default=None)


def pool_block(pool: Row, soft_limit: float) -> tuple[str, str | None] | None:
    if pool["billing"] == "api" and pool["spent_usd"] >= pool["authorized_usd"]:
        return "needs_authorization", None
    if pool["state"] == "exhausted":
        return "quota", pool["resets_at"]
    full = [w for w in live_windows(pool) if w["used"] >= soft_limit]
    if full:  # all of them have to reset
        return "quota", max((w["resets_at"] for w in full if w.get("resets_at")), default=None)
    return None


def track_record(tx: Tx, agent_id: str) -> tuple[int, int]:
    """How many of the recent attempts passed the checks, and how many there were. Without checks, none counts."""
    r, v = db.runs.c, db.verifications.c
    recent = tx.find(
        db.runs,
        r.agent_id == agent_id,
        r.kind == "work",
        r.outcome.in_(("completed", "failed", "timeout")),
        order=r.finished_at.desc(),
        limit=30,
    )
    commits = [run["end_commit"] for run in recent if run["outcome"] == "completed"]
    verdicts = tx.connection.execute(select(v.commit_sha, v.passed).where(v.commit_sha.in_(commits))).all()
    passed, checked = {commit for commit, ok in verdicts if ok}, {commit for commit, _ in verdicts}
    return sum(c in passed for c in commits), len(recent) - sum(c not in checked for c in commits)


def _or_neutral(value: float | None) -> float:
    return NEUTRAL if value is None else value


def failures_on(tx: Tx, agent_id: str, task_id: str) -> int:
    """Attempts of this agent on this task that ended badly or did not pass the checks."""
    r, v = db.runs.c, db.verifications.c
    count = 0
    for run in tx.find(db.runs, r.agent_id == agent_id, r.task_id == task_id, r.kind == "work", r.state == "finished"):
        failed_checks = tx.scalar(select(v.id).where(v.commit_sha == run["end_commit"], v.passed.is_(False)).limit(1))
        count += run["outcome"] in ("failed", "timeout") or (
            run["outcome"] == "completed" and failed_checks is not None
        )
    return count


def choose(tx: Tx, config: Config, task: Row, kind: str, unsuited: Collection[str] = ()) -> Decision:
    """`unsuited` agents have already failed at this very step. They get it again only if nobody else is free."""
    r = db.runs.c
    active: dict[str, int] = {}
    for run in tx.find(db.runs, r.state != "finished", r.agent_id.is_not(None)):
        active[run["agent_id"]] = active.get(run["agent_id"], 0) + 1
    pools = {p["id"]: p for p in tx.all(select(db.pools))}
    wrote = authors(tx, task["id"]) if kind == "review" and task["id"] else set()
    agents = {a["id"]: a for a in tx.find(db.agents, order=db.agents.c.id)}
    author_providers = {pools[agents[a]["pool_id"]]["provider"] for a in wrote if a in agents}
    pinned = task["pinned_agent"] if kind == "work" else None

    candidates = []
    for agent in agents.values():
        if agent["removed"]:
            continue
        pool = pools[agent["pool_id"]]
        c = Candidate(agent["id"], priority=agent["priority"])
        candidates.append(c)
        blocked = pool_block(pool, config.quota_soft_limit)
        if not agent["enabled"]:
            c.reason = "disabled"
        elif pinned and agent["id"] != pinned:
            c.reason = "not_pinned"
        elif not pinned and not adapter_for(agent["adapter"]).capabilities.automated:
            c.reason = "manual"
        elif kind not in agent["capabilities"]:
            c.reason = "role"
        elif agent["id"] in wrote:
            c.reason = "author"
        elif agent["health"] == "unavailable":
            c.reason = "unavailable"
        elif blocked:
            c.reason, c.until = blocked
        elif active.get(agent["id"], 0) >= agent["max_parallel"]:
            c.reason = "busy"
        elif pool["billing"] == "api" and any(
            active.get(a["id"]) for a in agents.values() if a["pool_id"] == pool["id"]
        ):
            c.reason = "busy"  # one paid run at a time, so that the remaining budget is known exactly
        c.eligible = not c.reason
        if not c.eligible:
            continue
        used, needs = utilisation(pool), task["needs"]
        c.passed, c.tried = track_record(tx, agent["id"])
        c.headroom = None if used is None else 1 - used
        c.skills = sum(n in agent["capabilities"] for n in needs) / len(needs) if needs else None
        success = (c.passed + 1) / (c.tried + 2)  # a single attempt proves little
        c.score = 0.4 * success + 0.3 * _or_neutral(c.headroom) + 0.3 * _or_neutral(c.skills)
        c.other_provider = kind == "review" and pool["provider"] not in author_providers
        if c.other_provider:
            c.score += 1.0  # a different model family is worth more than any other signal
        # After two bad attempts by the same agent, somebody else should look at it.
        c.demoted = agent["id"] in unsuited or (kind == "work" and failures_on(tx, agent["id"], task["id"]) >= 2)
    ranked = sorted((c for c in candidates if c.eligible), key=lambda c: (c.demoted, -c.priority, -c.score, c.agent_id))
    return Decision(agents[ranked[0].agent_id] if ranked else None, candidates)


def for_chat(tx: Tx, config: Config, wanted: str | None, tried: Collection[str] = ()) -> Row | None:
    """Who answers in a conversation: the wanted agent if it can, otherwise the best one that can.

    Never one that is paid by use. A question is typed quickly, and an amount is authorised for work.
    """
    pools = {p["id"]: p for p in tx.all(select(db.pools))}
    able = [
        a for a in tx.find(db.agents, db.agents.c.removed.is_(False), db.agents.c.enabled.is_(True))
        if a["id"] not in tried and a["health"] != "unavailable" and adapter_for(a["adapter"]).capabilities.automated
        and pools[a["pool_id"]]["billing"] != "api" and not pool_block(pools[a["pool_id"]], config.quota_soft_limit)
    ]  # fmt: skip
    ranked = sorted(
        able, key=lambda a: (a["id"] != wanted, -a["priority"], utilisation(pools[a["pool_id"]]) or 0, a["id"])
    )
    return ranked[0] if ranked else None


def overlaps(a: list[str], b: list[str]) -> bool:
    """Whether two declared path scopes may touch the same files. Undeclared scopes never block."""

    def stem(pattern: str) -> str:
        return pattern.split("*", 1)[0].split("?", 1)[0]

    return any(stem(x).startswith(stem(y)) or stem(y).startswith(stem(x)) for x in a for y in b)
