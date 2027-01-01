"""Read models for the dashboard, the CLI and the MCP server. Nothing here changes anything."""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from sqlalchemy import func, select, text

from . import __version__, db, isolation, messages
from .agents.registry import ADAPTERS, adapter_for
from .config import Config
from .db import Row, Tx
from .engine import handoff
from .engine.selection import live_windows, pool_block
from .engine.states import OBJECTIVE_FINAL, TASK_FINAL
from .git import Hub
from .runner.rundir import RunDir
from .service import is_paused
from .util import age_seconds, clip, now, size_of

RUN_SUMMARY = [
    c for c in db.runs.c if c.name not in ("signals", "out_offset", "err_offset", "lease_until", "workspace")
]  # fmt: skip


OBJECTIVE_SUMMARY = [c for c in db.objectives.c if c.name not in ("protected", "checks", "base_commit", "head_commit")]
# How many characters of a diff are sent: of each file, of all files together, and of a file somebody asks for.
EACH, TOGETHER, ALONE = 50_000, 1_000_000, 5_000_000
WORKING = ("running", "verifying", "reviewing", "integrating")
SMALL_STEPS = (
    "task.state", "task.waiting", "run.created", "run.started", "run.stopping", "checkpoint.created",
    "verification.finished", "chat.asked", "chat.stopping", "chat.answered",
)  # fmt: skip
STANDSTILL = ("busy", "quota", "needs_authorization", "unavailable", "author", "no_agent", "capacity", "engine_error")
"""Reasons of a task that waits for something outside of its objective."""
STALLED_CREATED_SECONDS = 120.0
SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"([#?&]token=)[^\s&\"'<>]+", re.IGNORECASE), r"\1***"),
    (re.compile(r"(Bearer\s+)[^\s\"',;]+", re.IGNORECASE), r"\1***"),
    (re.compile(r"((?:Authorization|X-Orbit-Key)\s*:\s*)(?:Bearer\s+)?[^\s\"',;]+", re.IGNORECASE), r"\1***"),
    (re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/\s:@]+):([^/\s@]+)@"), r"\1***:***@"),
    (
        re.compile(
            r"\b([A-Z0-9_]*(?:API_KEY|ACCESS_TOKEN|AUTH_TOKEN|SECRET_KEY|PASSWORD|PRIVATE_KEY|ORBIT_KEY|TOKEN)"
            r"\s*[=:]\s*['\"]?)([^\s'\",;]+)",
            re.IGNORECASE,
        ),
        r"\1***",
    ),
    (
        re.compile(
            r"\b(?:sk-[A-Za-z0-9_-]{8,}|AIza[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{16,}|"
            r"github_pat_[A-Za-z0-9_]{16,}|xox[baprs]-[A-Za-z0-9-]{10,})\b"
        ),
        "***",
    ),
)


def _runs(tx: Tx, *conditions: Any) -> list[Row]:
    r = db.runs.c
    rows = tx.all(select(*RUN_SUMMARY).where(*conditions).order_by(r.created_at, r.id))
    return [{**row, "error": messages.detail(row["error"] or "")} for row in rows]


def objectives(tx: Tx, *conditions: Any, order: Any = None, limit: int = 1000) -> list[Row]:
    """What a list shows of each objective, newest first."""
    o, t = db.objectives.c, db.tasks.c
    order = o.created_at.desc() if order is None else order
    rows = tx.all(select(*OBJECTIVE_SUMMARY).where(*conditions).order_by(order, o.id).limit(limit))
    states = select(t.objective_id, t.state, func.count().label("n")).where(t.objective_id.in_([x["id"] for x in rows]))
    counts: dict[str, dict[str, int]] = {}
    for row in tx.all(states.group_by(t.objective_id, t.state)):
        counts.setdefault(row["objective_id"], {})[row["state"]] = row["n"]
    idle = _standstill(tx, rows)
    return [{**x, "tasks": counts.get(x["id"], {}), **_waiting(x, idle)} for x in rows]


def _waiting(objective: Row, idle: dict[str, str]) -> dict[str, Any]:
    """Whether nothing happens although nobody has stopped it, and why."""
    why = messages.note(objective["note"]) or idle.get(objective["id"], "")
    return {"why": why, "waits": bool(why) and not objective["held"] and objective["state"] in ("planning", "active")}


def _standstill(tx: Tx, objectives: list[Row]) -> dict[str, str]:
    """For active objectives in which nobody works: which task has to wait, and for what."""
    t, a, r = db.tasks.c, db.approvals.c, db.runs.c
    active = [o["id"] for o in objectives if o["state"] == "active"]
    if not active:
        return {}
    rows = tx.find(db.tasks, t.objective_id.in_(active), t.state.not_in(TASK_FINAL))
    asked = {x["task_id"] for x in tx.find(db.approvals, a.objective_id.in_(active), a.state == "pending")}
    running = {x["objective_id"] for x in tx.find(db.runs, r.objective_id.in_(active), r.state != "finished")}

    def stalled(task: Row) -> bool:
        return bool(task["held"] or task["id"] in asked or (task["note"] or {}).get("code") in STANDSTILL)

    busy = running | {x["objective_id"] for x in rows if x["state"] in WORKING and not stalled(x)}
    # What needs the user comes first.
    rows.sort(key=lambda x: (x["state"] != "blocked" and x["id"] not in asked, x["created_at"], x["key"]))
    found: dict[str, str] = {}
    for task in rows:
        why = ""
        if task["held"]:
            why = messages.label("task_state", "paused")
        elif task["state"] == "blocked":
            why = messages.note(task["note"])
        elif task["id"] in asked:
            why = messages.label("reason", "decision")
        elif (task["note"] or {}).get("code") in STANDSTILL:
            why = messages.note(task["note"])
        if why and task["objective_id"] not in busy:
            found.setdefault(task["objective_id"], f"{task['key']}: {why}")
    return found


def overview(tx: Tx, finished: int = 40, soft_limit: float = 1.0) -> dict[str, Any]:
    """Everything the main screen shows. Of the finished objectives only the latest: see `objectives` for all."""
    o, m = db.objectives.c, db.memory.c
    known = {p["id"]: p for p in pools(tx)}
    memory_counts = {
        row["project_id"]: int(row["n"])
        for row in tx.all(
            select(m.project_id, func.count().label("n")).where(m.status == "active").group_by(m.project_id)
        )
    }
    runs_active = active_runs(tx)
    chats_active = active_chats(tx)
    paused = is_paused(tx)
    pending = approvals(tx, limit=100)
    extra = []
    if len(pending) == 100:
        # The tray needs identities beyond the dashboard page, without expanding every request.
        a = db.approvals.c
        extra = tx.all(select(a.id, a.kind).where(a.state == "pending", a.id.not_in([r["id"] for r in pending])))
    return {
        "projects": [
            {**p, "memory_entries": memory_counts.get(p["id"], 0)}
            for p in tx.find(db.projects, order=db.projects.c.name)
        ],
        "agents": _enriched_agents(tx, known, runs_active, chats_active, paused, soft_limit),
        "pools": [pool(p) for p in known.values()],
        "objectives": [
            *objectives(tx, o.state.not_in(OBJECTIVE_FINAL)),
            *objectives(tx, o.state.in_(OBJECTIVE_FINAL), order=o.updated_at.desc(), limit=finished),
        ],
        "approvals": pending,
        "extra_approvals": extra,
        "active_runs": runs_active,
        "active_chats": chats_active,
        "cursor": last_event(tx),
    }


def _enriched_agents(
    tx: Tx,
    known_pools: dict[str, Row],
    runs_active: list[Row],
    chats_active: list[Row],
    paused: bool,
    soft_limit: float,
) -> list[Row]:
    rows = agents(tx)
    last_runs = _last_runs(tx, [a["id"] for a in rows])
    work_by_agent: dict[str, dict[str, Any]] = {}
    for run_row in runs_active:
        aid = run_row.get("agent_id")
        if aid and aid not in work_by_agent:
            work_by_agent[aid] = {
                "kind": run_row["kind"],
                "id": run_row["id"],
                "objective_id": run_row["objective_id"],
                "objective_title": run_row.get("objective_title"),
                "task_id": run_row["task_id"],
                "task_key": run_row.get("task_key"),
                "chat_id": None,
                "chat_title": None,
                "started_at": run_row["started_at"],
                "activity": (run_row.get("activity") or {}).get("text"),
            }
    for chat_row in chats_active:
        aid = chat_row.get("agent_id")
        if aid and aid not in work_by_agent:
            work_by_agent[aid] = {
                "kind": "chat",
                "id": chat_row["id"],
                "objective_id": None,
                "objective_title": None,
                "task_id": None,
                "task_key": None,
                "chat_id": chat_row["chat_id"],
                "chat_title": chat_row["chat_title"],
                "started_at": chat_row["started_at"],
                "activity": chat_row["last_step"],
            }
    enriched = []
    for a in rows:
        pool_row = known_pools[a["pool_id"]]
        current = work_by_agent.get(a["id"])
        enriched.append(
            {
                **agent(a),
                "obstacle": obstacle(a, pool_row, soft_limit),
                "runtime_state": _runtime_state(a, pool_row, current, paused, soft_limit),
                "current_work": current,
                "last_run": last_runs.get(a["id"]),
            }
        )
    return enriched


def _runtime_state(
    agent_row: Row, pool_row: Row, current_work: dict[str, Any] | None, paused: bool, soft_limit: float
) -> str:
    if current_work is not None:
        return "working"
    if not agent_row["enabled"]:
        return "disabled"
    if agent_row["health"] == "unavailable":
        return "unavailable"
    if paused:
        return "paused"
    blocked = pool_block(pool_row, soft_limit)
    if blocked and blocked[0] == "quota":
        return "waiting_quota"
    return "idle"


def _last_runs(tx: Tx, agent_ids: list[str]) -> dict[str, dict[str, Any]]:
    if not agent_ids:
        return {}
    r = db.runs.c
    ranked = (
        select(
            r.id, r.agent_id, r.kind, r.outcome, r.error, r.finished_at, r.task_id, r.objective_id,
            func.row_number()
            .over(partition_by=r.agent_id, order_by=(r.finished_at.desc(), r.created_at.desc(), r.id.desc()))
            .label("rn"),
        )
        .where(r.agent_id.in_(agent_ids), r.state == "finished")
        .subquery()
    )  # fmt: skip
    rows = _with_names(tx, tx.all(select(ranked).where(ranked.c.rn == 1)))
    return {
        row["agent_id"]: {
            "id": row["id"],
            "kind": row["kind"],
            "outcome": row["outcome"],
            "error": messages.detail(row["error"] or ""),
            "finished_at": row["finished_at"],
            "task_key": row["task_key"],
            "objective_title": row["objective_title"],
        }
        for row in rows
    }


def agents(tx: Tx) -> list[Row]:
    a = db.agents.c
    return tx.find(db.agents, a.removed.is_(False), order=(a.priority.desc(), a.id))


def pools(tx: Tx) -> list[Row]:
    return tx.find(db.pools, db.pools.c.removed.is_(False), order=db.pools.c.id)


def project(tx: Tx, row: Row) -> Row:
    count = select(func.count()).select_from(db.memory).where(db.memory.c.project_id == row["id"])
    return {**row, "memory_entries": tx.scalar(count.where(db.memory.c.status == "active"))}


def agent(row: Row) -> Row:
    adapter = ADAPTERS[row["adapter"]]
    c = adapter.capabilities
    return {
        **row,
        # Settings may contain values the user considers private, such as tokens for a proxy.
        "config": {**row["config"], **({"env": sorted(row["config"]["env"])} if "env" in row["config"] else {})},
        "problem": problem(row),
        "remedy": {
            "not_installed": adapter.install_hint,
            "not_signed_in": adapter.login_hint,
            "auth_error": adapter.login_hint,
        }.get((row["health_detail"] or "").partition(":")[0], ""),
        "adapter_title": adapter.title,
        "automated": c.automated,
        "integration": c.status,
    }


def obstacle(agent: Row, pool: Row, soft_limit: float) -> str:
    """Why an agent would not begin now, also with a task that only it may do. Nothing if it could."""
    code, until = pool_block(pool, soft_limit) or ("", None)
    code = "disabled" if not agent["enabled"] else "unavailable" if agent["health"] == "unavailable" else code
    return messages.fill(messages.TEXTS["candidate"].get(code, ""), {"until": until})


def problem(agent: Row) -> str:
    """Why an agent cannot work, from the last check, which is stored as "code: detail"."""
    code, _, detail = (agent["health_detail"] or "").partition(": ")
    if code in ("", "ready"):
        return ""
    return f"{messages.label('probe', code)}: {messages.detail(detail)}".removesuffix(": ")


def pool(row: Row) -> Row:
    current = {w["name"] for w in live_windows(row)}
    return {**row, "windows": [{**w, "current": w["name"] in current} for w in row["windows"]]}


def approvals(tx: Tx, state: str = "pending", limit: int = 100) -> list[Row]:
    a = db.approvals.c
    order = a.created_at if state == "pending" else a.decided_at.desc()
    return _explained(tx, tx.find(db.approvals, a.state == state, order=order, limit=limit))


def _explained(tx: Tx, approvals: list[Row]) -> list[Row]:
    """Requests with the names of what they are about, and in words what led to them."""
    t = db.tasks.c
    for row in approvals:
        kind, detail = row["kind"], row["detail"]
        if kind == "plan" and row["state"] == "pending":  # tasks can be taken out of a plan
            left = select(func.count()).where(t.objective_id == row["objective_id"], t.state == "draft")
            row["detail"] = {**detail, "tasks": tx.scalar(left)}
        row["why"] = messages.label("why_review", detail["why"]) if kind == "review" else ""
        if kind == "blocked":
            row["why"] = messages.note(detail)
        if row["state"] == "pending":
            row["failing"] = _failing(tx, row) if kind == "blocked" else []
            task = tx.get(db.tasks, row["task_id"]) if kind == "review" else {"criteria": []}
            row["judge"] = [c["text"] for c in task["criteria"] if not c.get("check")]
    return _with_names(tx, approvals)


def _failing(tx: Tx, request: Row) -> list[dict[str, str]]:
    """The commands that did not pass when somebody was asked for help, with the end of what they printed."""
    v, task_id = db.verifications.c, request["task_id"]
    about = [v.task_id == task_id] if task_id else [v.objective_id == request["objective_id"], v.purpose == "objective"]
    latest = tx.find(db.verifications, *about, order=v.created_at.desc(), limit=1)
    results = [r for r in latest[0]["results"] if not r["passed"]] if latest else []
    return [{"run": r["run"], "output": clip(r["output"].strip(), 800, tail=True)} for r in results[:5]]


def active_runs(tx: Tx) -> list[Row]:
    r, e = db.runs.c, db.run_events.c
    rows = tx.all(select(*RUN_SUMMARY).where(r.state != "finished").order_by(r.created_at))
    activities: dict[str, dict[str, Any]] = {}
    if run_ids := [row["id"] for row in rows]:
        latest_seq = (
            select(e.run_id, func.max(e.seq).label("seq"))
            .where(e.run_id.in_(run_ids), e.kind.in_(("message", "tool", "note")))
            .group_by(e.run_id)
            .subquery()
        )
        latest_rows = tx.all(
            select(e.run_id, e.ts, e.kind, e.text).join(
                latest_seq, (e.run_id == latest_seq.c.run_id) & (e.seq == latest_seq.c.seq)
            )
        )
        activities = {row["run_id"]: {k: row[k] for k in ("ts", "kind", "text")} for row in latest_rows}
    for row in rows:
        row["activity"] = activities.get(row["id"])
    return _with_names(tx, rows)


def active_chats(tx: Tx) -> list[Row]:
    m, c, p = db.chat_messages.c, db.chats.c, db.projects.c
    rows = tx.all(
        select(
            m.id, m.chat_id, c.title.label("chat_title"), m.project_id, p.name.label("project_name"),
            m.agent_id, m.state, m.created_at, m.started_at, m.steps,
        )
        .join(db.chats, c.id == m.chat_id)
        .join(db.projects, p.id == c.project_id)
        .where(m.state != "finished")
        .order_by(m.created_at)
    )  # fmt: skip
    return [
        {
            "id": row["id"],
            "chat_id": row["chat_id"],
            "chat_title": row["chat_title"],
            "project_id": row["project_id"],
            "project_name": row["project_name"],
            "agent_id": row["agent_id"],
            "state": row["state"],
            "created_at": row["created_at"],
            "started_at": row["started_at"],
            "last_step": row["steps"][-1].get("text") if row["steps"] else None,
        }
        for row in rows
    ]


def diagnostics(tx: Tx, config: Config, *, compact: bool = False) -> dict[str, Any]:
    """System health snapshot: database integrity, disk usage, stalled runs, recent errors and redacted logs."""
    from . import background
    from .engine.engine import daemon_running

    paused = is_paused(tx)
    if compact:
        # Chat needs counts only. Avoid integrity checks, directory scans and log reads per turn.
        errors = select(db.events.c.id).where(db.events.c.type == "engine.error").limit(20)
        return {
            "running": daemon_running(config.home),
            "paused": paused,
            "free_bytes": background.free_space(config),
            "isolation": {"mode": config.isolation, "works": isolation.works()[0]},
            "recent_engine_errors": len(tx.all(errors)),
        }
    known = {p["id"]: p for p in pools(tx)}
    runs_active = active_runs(tx)
    chats_active = active_chats(tx)
    agent_rows = _enriched_agents(tx, known, runs_active, chats_active, paused, config.quota_soft_limit)

    backend = tx.connection.dialect.name
    schema_raw = tx.scalar(select(db.meta.c.value).where(db.meta.c.key == "schema_version"))
    schema_version = int(schema_raw) if schema_raw is not None else db.SCHEMA_VERSION
    try:
        if backend == "sqlite":
            check_rows = [str(r[0]) for r in tx.connection.execute(text("PRAGMA integrity_check")).fetchall()]
            integrity_ok = check_rows == ["ok"]
            integrity_detail = "ok" if integrity_ok else "; ".join(check_rows[:5])
        else:
            integrity_ok = tx.connection.execute(text("SELECT 1")).scalar() == 1
            integrity_detail = "ok" if integrity_ok else "unreachable"
    except Exception as error:
        integrity_ok = False
        integrity_detail = str(error)

    works, why = isolation.works()
    e = db.events.c
    err_rows = _with_names(tx, tx.find(db.events, e.type == "engine.error", order=e.id.desc(), limit=20))
    recent_errors = [
        {
            "id": row["id"],
            "ts": row["ts"],
            "what": row["data"].get("what"),
            "error": messages.detail(str(row["data"].get("error", ""))),
            "text": messages.event(row),
            "project_id": row["project_id"],
            "project_name": row["project_name"],
            "objective_id": row["objective_id"],
            "objective_title": row["objective_title"],
            "task_id": row["task_id"],
            "task_key": row["task_key"],
            "run_id": row["run_id"],
        }
        for row in err_rows
    ]
    counts = {
        "projects": int(tx.scalar(select(func.count()).select_from(db.projects)) or 0),
        "objectives": int(tx.scalar(select(func.count()).select_from(db.objectives)) or 0),
        "active_objectives": int(
            tx.scalar(
                select(func.count()).select_from(db.objectives).where(db.objectives.c.state.not_in(OBJECTIVE_FINAL))
            )
            or 0
        ),
        "tasks": int(tx.scalar(select(func.count()).select_from(db.tasks)) or 0),
        "active_runs": len(runs_active),
        "active_chats": len(chats_active),
        "pending_approvals": int(
            tx.scalar(select(func.count()).select_from(db.approvals).where(db.approvals.c.state == "pending")) or 0
        ),
        "agents": len(agent_rows),
        "pools": len(known),
    }
    return {
        "version": __version__,
        "running": daemon_running(config.home),
        "paused": paused,
        "db": {
            "backend": backend,
            "schema_version": schema_version,
            "integrity_ok": integrity_ok,
            "integrity_detail": integrity_detail,
        },
        "disk": {
            "free_bytes": background.free_space(config),
            "home_bytes": size_of(config.home),
        },
        "isolation": {"mode": config.isolation, "works": works, "detail": messages.detail(why)},
        "counts": counts,
        "stalled_runs": _stalled_runs(tx, config, runs_active),
        "recent_errors": recent_errors,
        "agents": agent_rows,
        "log_tail": _read_log_tail(config),
    }


def _stalled_runs(tx: Tx, config: Config, runs_active: list[Row]) -> list[dict[str, Any]]:
    if not runs_active:
        return []
    ext_ids = [r["id"] for r in runs_active if r["executor"] == "external"]
    leases: dict[str, str | None] = {}
    if ext_ids:
        leases = {
            row["id"]: row["lease_until"]
            for row in tx.all(select(db.runs.c.id, db.runs.c.lease_until).where(db.runs.c.id.in_(ext_ids)))
        }
    current_time = now()
    stalled: list[dict[str, Any]] = []
    for run_row in runs_active:
        reason = ""
        ref_ts = run_row["started_at"] or run_row["created_at"]
        if run_row["state"] == "created":
            if age_seconds(run_row["created_at"]) > STALLED_CREATED_SECONDS:
                reason = "stuck_created"
        elif run_row["executor"] == "external":
            lease = leases.get(run_row["id"])
            if lease and lease < current_time:
                reason = "lease_expired"
        else:
            rundir = RunDir(config.runs / run_row["id"])
            last_ts = (run_row.get("activity") or {}).get("ts") or ref_ts
            if not rundir.alive() and rundir.result() is None:
                reason = "supervisor_dead"
            elif (
                config.run_timeout and run_row["started_at"] and age_seconds(run_row["started_at"]) > config.run_timeout
            ):
                reason = "run_timeout"
            elif config.idle_timeout and age_seconds(last_ts) > config.idle_timeout:
                reason = "idle_timeout"
        if reason:
            stalled.append(
                {
                    "id": run_row["id"],
                    "kind": run_row["kind"],
                    "agent_id": run_row["agent_id"],
                    "state": run_row["state"],
                    "objective_id": run_row["objective_id"],
                    "objective_title": run_row.get("objective_title"),
                    "task_id": run_row["task_id"],
                    "task_key": run_row.get("task_key"),
                    "created_at": run_row["created_at"],
                    "started_at": run_row["started_at"],
                    "age_seconds": round(max(0.0, age_seconds(ref_ts)), 1),
                    "reason": reason,
                }
            )
    return stalled


def _redact_secrets(text: str, extra_secrets: Iterable[str] = ()) -> str:
    for secret in extra_secrets:
        if secret:
            text = text.replace(secret, "***")
    for pattern, replacement in SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def _read_log_tail(config: Config, max_lines: int = 80, max_bytes: int = 65536) -> list[str]:
    log_path = config.home / "serve.log"
    if not log_path.exists():
        return []
    try:
        size = log_path.stat().st_size
        start = max(0, size - max_bytes)
        with open(log_path, "rb") as handle:
            handle.seek(start)
            raw = handle.read(max_bytes)
    except OSError:
        return []
    text_data = raw.decode("utf-8", errors="replace")
    lines = text_data.splitlines()
    if start > 0 and lines:
        lines = lines[1:]
    extra: list[str] = []
    if config.token_file.exists():
        try:
            token = config.token_file.read_text(encoding="utf-8").strip()
            if token:
                extra.append(token)
        except OSError:
            pass
    return [_redact_secrets(line, extra) for line in lines[-max_lines:]]


def objective(tx: Tx, objective_id: str) -> dict[str, Any]:
    row = tx.get(db.objectives, objective_id)
    t, d, r, v, a = db.tasks.c, db.task_deps.c, db.runs.c, db.verifications.c, db.approvals.c
    tasks = tx.find(db.tasks, t.objective_id == objective_id, order=(t.created_at, t.key))
    ids = [x["id"] for x in tasks]
    needs: dict[str, list[str]] = {}
    for edge in tx.all(select(d.task_id, d.depends_on).where(d.task_id.in_(ids))):
        needs.setdefault(edge["task_id"], []).append(edge["depends_on"])
    runs = _runs(tx, r.objective_id == objective_id)
    checks = tx.find(db.verifications, v.objective_id == objective_id, order=v.created_at)
    latest = {x["task_id"]: x for x in checks if x["purpose"] == "task"}
    judged = {
        x["task_id"]: x for x in tx.find(db.reviews, db.reviews.c.task_id.in_(ids), order=db.reviews.c.created_at)
    }
    for task in tasks:
        task["depends_on"] = needs.get(task["id"], [])
        task["why"] = messages.note(task["note"])
        found, review = latest.get(task["id"]), judged.get(task["id"])
        approved = bool(
            review
            and review["verdict"] == "approve"
            and review["commit_sha"] == task["head_commit"]
            and not task["merge_parent"]
        )
        task["criteria"] = [
            {**c, "status": "passed"} if approved and not c.get("check") else c
            for c in handoff.criteria_status(task, found)
        ]
        # While somebody is working, the last results belong to an earlier state of the files.
        task["criteria_current"] = bool(found and found["commit_sha"] == task["head_commit"])
        task["runs"] = [x["id"] for x in runs if x["task_id"] == task["id"]]
    final = [x for x in checks if x["purpose"] == "objective"]
    h = db.handoffs.c
    transfers = tx.all(
        select(h.id, h.task_id, h.from_run_id, h.to_run_id, h.reason)
        .where(h.task_id.in_(ids), h.from_run_id.is_not(None))
        .order_by(h.created_at)
    )
    return {
        **row,
        **_waiting(row, _standstill(tx, [row])),
        "project_name": tx.get(db.projects, row["project_id"])["name"],
        "tasks": tasks,
        "runs": runs,
        "handoffs": transfers,
        "verdicts": {
            x["run_id"]: {"passed": sum(c["passed"] for c in x["results"]), "total": len(x["results"])} for x in checks
        },
        "final_check": final[-1] if final else None,
        "approvals": _explained(
            tx, tx.find(db.approvals, a.objective_id == objective_id, order=a.created_at.desc(), limit=50)
        ),
        "usage": usage(tx, r.objective_id == objective_id),
        "cursor": last_event(tx),
    }


def usage(tx: Tx, *conditions: Any, answers: Iterable[Row] = ()) -> list[dict[str, Any]]:
    """What each agent used, as far as its CLI reported it. `answers` are those in conversations."""
    r = db.runs.c
    totals: dict[str, dict[str, Any]] = {}
    for run in [*tx.find(db.runs, r.agent_id.is_not(None), *conditions, order=r.created_at), *answers]:
        entry = totals.setdefault(
            run["agent_id"],
            {"agent_id": run["agent_id"], "runs": 0, "input_tokens": 0, "cached_tokens": 0, "output_tokens": 0,
             "cost_usd": None, "unreported": 0, "simulated": False},
        )  # fmt: skip
        entry["runs"] += 1
        reported = run["usage"] or {}
        if not reported:
            entry["unreported"] += run["state"] == "finished"
        entry["simulated"] |= reported.get("source") == "simulated"
        for key in ("input_tokens", "cached_tokens", "output_tokens"):
            entry[key] += reported.get(key) or 0
        if reported.get("cost_usd") is not None:
            entry["cost_usd"] = (entry["cost_usd"] or 0) + reported["cost_usd"]
    return list(totals.values())


def task(tx: Tx, task_id: str) -> dict[str, Any]:
    """The whole history of a task, in the order it happened."""
    row = tx.get(db.tasks, task_id)
    r, c, h, v, w = db.runs.c, db.checkpoints.c, db.handoffs.c, db.verifications.c, db.reviews.c
    handoffs = tx.find(db.handoffs, h.task_id == task_id, order=h.created_at)
    return {
        **row,
        "runs": _runs(tx, r.task_id == task_id),
        "checkpoints": tx.find(db.checkpoints, c.task_id == task_id, order=(c.created_at, c.seq)),
        "handoffs": [{k: x[k] for k in x if k != "packet"} for x in handoffs],
        "verifications": tx.find(db.verifications, v.task_id == task_id, order=v.created_at),
        "reviews": tx.find(db.reviews, w.task_id == task_id, order=w.created_at),
    }


def run(tx: Tx, run_id: str) -> dict[str, Any]:
    row = tx.get(db.runs, run_id)
    created = tx.find(db.events, db.events.c.run_id == run_id, db.events.c.type == "run.created", limit=1)
    row = {k: v for k, v in row.items() if k not in ("signals", "out_offset", "err_offset")}
    row["error"] = messages.detail(row["error"] or "")
    row["candidates"] = created[0]["data"].get("candidates", []) if created else []
    for candidate in row["candidates"]:
        candidate["why"] = messages.fill(messages.TEXTS["candidate"].get(candidate["reason"], ""), candidate)
    task_row = tx.maybe(db.tasks, row["task_id"])
    row["task_key"] = task_row["key"] if task_row else None
    row["task_title"] = task_row["title"] if task_row else None
    row["objective_title"] = tx.get(db.objectives, row["objective_id"])["title"]
    row["handoff"] = None
    for h in tx.find(db.handoffs, db.handoffs.c.to_run_id == run_id):
        before = tx.maybe(db.runs, h["from_run_id"])
        row["handoff"] = {k: h[k] for k in ("id", "reason", "from_run_id", "created_at")}
        row["handoff"]["from_agent"] = before["agent_id"] if before else None
    row["verification"] = next(iter(tx.find(db.verifications, db.verifications.c.run_id == run_id)), None)
    row["review"] = next(iter(tx.find(db.reviews, db.reviews.c.run_id == run_id)), None)
    return row


def run_events(tx: Tx, run_id: str, after: int = 0, limit: int = 500) -> list[Row]:
    e = db.run_events.c
    return tx.find(db.run_events, e.run_id == run_id, e.seq > after, order=e.seq, limit=limit)


def brief(tx: Tx, handoff_id: str) -> dict[str, Any]:
    """A stored handoff with the text the agent received."""
    row = tx.get(db.handoffs, handoff_id)
    run_row = tx.get(db.runs, row["to_run_id"])
    protected = tx.get(db.objectives, run_row["objective_id"])["protected"]
    return {**row, "brief": handoff.render(row["packet"], sorted(protected)), "to_agent": run_row["agent_id"]}


def events(
    tx: Tx, before: int | None = None, after: int | None = None, limit: int = 100, main: bool = False,
    **references: str | None,
) -> list[Row]:  # fmt: skip
    """History, newest first. With `after`, oldest first: what happened since. `main` leaves out the small steps."""
    e = db.events.c
    conditions = [e[k] == v for k, v in references.items() if v]
    if main:
        conditions += [
            e.type.not_in(SMALL_STEPS),
            (e.type != "run.finished") | (e.data["kind"].as_string() != "verify"),
        ]
    if before is not None:
        conditions.append(e.id < before)
    if after is not None:
        conditions.append(e.id > after)
    rows = tx.find(db.events, *conditions, order=e.id if after is not None else e.id.desc(), limit=limit)
    for row in rows:
        row["text"] = messages.event(row)
    return _with_names(tx, rows)


def last_event(tx: Tx) -> int:
    return tx.scalar(select(func.max(db.events.c.id))) or 0


def project_memory(tx: Tx, project_id: str) -> list[Row]:
    m = db.memory.c
    return tx.find(db.memory, m.project_id == project_id, order=(m.status, m.created_at.desc()))


def adapters() -> list[dict[str, Any]]:
    """Every kind of agent NEXUS can work with, and whether its program is ready on this machine."""
    found = []
    for name, cls in ADAPTERS.items():
        if name == "mock":
            continue  # without the script of the demo or of a test, it can do nothing
        probe = adapter_for(name).probe()
        c = cls.capabilities
        found.append({
            "name": name, "title": cls.title, "provider": cls.provider, "automated": c.automated, "status": c.status,
            "structured_output": c.structured_output, "usage": c.usage, "quota": c.quota, "cost": c.cost,
            "install_hint": cls.install_hint, "login_hint": cls.login_hint,
            "probe": {"status": probe.status, "version": probe.version, "detail": probe.detail},
        })  # fmt: skip
    return found


def change_range(tx: Tx, kind: str, row_id: str) -> tuple[str, str, str]:
    """Project, old commit and new commit of a change."""
    if kind == "objective":
        row = tx.get(db.objectives, row_id)
        return row["project_id"], row["base_commit"], row["head_commit"]
    if kind == "checkpoint":
        row = tx.get(db.checkpoints, row_id)
        return tx.get(db.runs, row["run_id"])["project_id"], row["parent_sha"], row["commit_sha"]
    if kind == "run":
        row = tx.get(db.runs, row_id)
        return row["project_id"], row["start_commit"], row["end_commit"]
    row = tx.get(db.tasks, row_id)
    objective_row = tx.get(db.objectives, row["objective_id"])
    old = row["base_commit"] or objective_row["head_commit"]
    return objective_row["project_id"], old, row["head_commit"] or old


def changes(hub: Hub, old: str, new: str, path: str | None = None) -> dict[str, Any]:
    """Changed files with statistics and their diffs. `cut` marks those that are longer than what is sent."""
    changed = [c for c in hub.changes(old, new) if path in (None, c.path)] if old != new else []
    diffs = hub.diffs(old, new, path) if changed else {}
    each, room = (ALONE, ALONE) if path else (EACH, TOGETHER)
    files = []
    for change in changed:
        text = diffs.get(change.path, "")
        limit = min(each, room)
        shown = text if len(text) <= limit else text[:limit].rpartition("\n")[0]
        room -= len(shown)
        files.append({**vars(change), "diff": shown, "cut": len(shown) < len(text)})
    return {"old": old, "new": new, "files": files}


def _with_names(tx: Tx, rows: list[Row]) -> list[Row]:
    """Add the names of what a row refers to, so that lists read without further requests."""
    wanted = {
        "project_id": (db.projects, "name", "project_name"),
        "objective_id": (db.objectives, "title", "objective_title"),
        "task_id": (db.tasks, "key", "task_key"),
    }
    for column, (table, field, target) in wanted.items():
        ids = {row[column] for row in rows if row.get(column)}
        names = {}
        if ids:
            found = tx.all(select(table.c.id, table.c[field]).where(table.c.id.in_(ids)))
            names = {x["id"]: x[field] for x in found}
        for row in rows:
            row[target] = names.get(row.get(column))
    return rows
