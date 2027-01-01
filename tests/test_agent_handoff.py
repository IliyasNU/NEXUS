"""Context preservation, cross-provider handoff, progressive backoff, and anti-loop guards."""

from __future__ import annotations

import json
import stat
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import event as sa_event

from lab import Lab
from nexus import db, demo
from nexus.agents import base
from nexus.agents.antigravity import Antigravity
from nexus.agents.base import classify, fold
from nexus.agents.claude_code import ClaudeCode
from nexus.agents.codex import Codex
from nexus.engine import handoff, selection
from nexus.util import in_seconds, iso, new_id, now, parse_iso


@pytest.fixture
def lab(tmp_path: Path, database_url: str) -> Lab:
    return Lab(tmp_path / "home", database_url)


def _digest(adapter: base.Adapter, *lines: dict[str, Any] | str, stream: str = "stdout") -> dict[str, Any]:
    signals: dict[str, Any] = {}
    for line in lines:
        text = line if isinstance(line, str) else json.dumps(line)
        for ev in adapter.parse(stream, text):
            fold(signals, ev, "2026-12-31T10:00:00.000000Z")
    return signals


def _script(tmp_path: Path, name: str, body: str) -> Path:
    path = tmp_path / name
    path.write_text(f"#!{sys.executable}\n{body}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _simple_plan(
    checks: list[dict[str, Any]] | None = None, criteria: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    checks = checks or [
        {"id": "first", "run": "test -f a.txt"},
        {"id": "second", "run": "test -f b.txt"},
    ]
    criteria = criteria or [
        {"id": "first", "text": "a.txt exists", "check": "first"},
        {"id": "second", "text": "b.txt exists", "check": "second"},
    ]
    return {
        "title": "Handoff checks",
        "tasks": [
            {
                "key": "t1",
                "title": "Build a and b",
                "description": "Create a.txt and b.txt",
                "checks": checks,
                "criteria": criteria,
                "review": False,
            }
        ],
    }


# -- 1. Context preservation across 3 agents, todo, stop reasons, render --------------------------


def test_progress_preserved_across_three_agent_chain_when_middle_agent_hits_quota_silently(
    lab: Lab, user_repo: Path
) -> None:
    """Agent 1 records Done/Decisions/Risks; Agent 2 changes a file and hits quota without touching PROGRESS.md;
    Agent 3 still receives all accumulated notes in both the handoff packet and pre-filled .nexus/PROGRESS.md."""
    lab.agent("alpha", provider="anthropic", stop={"after": 2, "how": "quota"}, priority=3)
    # Beta is silent (never updates PROGRESS.md) and hits quota after doing 1 item.
    lab.agent("beta", provider="google", stop={"after": 1, "how": "quota"}, silent=True, priority=2)
    lab.agent("gamma", provider="openai", priority=1)

    project = lab.nexus.add_project(user_repo)
    objective = lab.nexus.create_objective(project["id"], demo.objective())
    lab.until_objective(objective["id"], "acceptance", timeout=45)

    runs = lab.runs("work")
    assert [(r["agent_id"], r["outcome"]) for r in runs] == [
        ("alpha", "quota_exhausted"),
        ("beta", "quota_exhausted"),
        ("gamma", "completed"),
    ]

    # Beta's workspace got pre-filled PROGRESS.md with alpha's decisions, and gamma's handoff preserved everything.
    handoffs = lab.rows(db.handoffs)
    assert len(handoffs) == 3
    gamma_packet = handoffs[2]["packet"]
    progress = gamma_packet["claims"]["progress"]
    assert any("add" in item for item in progress["done"])
    assert any("format marker:" in item for item in progress["decisions"])
    assert any("never reused" in item for item in progress["decisions"])

    # Pre-filled PROGRESS.md generated for gamma includes passed criteria, decisions, and remaining items.
    prefilled = handoff.parse_progress(handoff.progress_file(gamma_packet))
    assert any("add:" in item for item in prefilled["done"])
    assert any("done:" in item for item in prefilled["done"])
    assert any("format marker:" in item for item in prefilled["decisions"])
    assert any("delete:" in item for item in prefilled["remaining"])
    assert any("persist:" in item for item in prefilled["remaining"])

    # Gamma used alpha's decision even though beta ran in between without editing PROGRESS.md.
    store_py = lab.nexus.hub(project["id"]).read_file(lab.objective(objective["id"])["head_commit"], "todo/store.py")
    assert f"'format': '{runs[0]['id']}'" in store_py


def test_build_packet_merges_checkpoints_and_includes_todo_stop_reason_and_passed_guidance(
    lab: Lab, user_repo: Path
) -> None:
    lab.agent("alpha", provider="openai")
    project = lab.nexus.add_project(user_repo)
    objective = lab.nexus.create_objective(project["id"], _simple_plan())
    task = lab.task("t1")
    hub = lab.nexus.hub(project["id"])
    base_commit = objective["base_commit"]
    long_error = "Quota exhausted on primary window: " + ("x" * 400)

    with lab.store.write() as tx:
        tx.update(db.tasks, task["id"], base_commit=base_commit, head_commit=base_commit)
        run1 = tx.insert(
            db.runs,
            id=new_id("run"),
            project_id=project["id"],
            objective_id=objective["id"],
            task_id=task["id"],
            kind="work",
            purpose="",
            seq=1,
            agent_id="alpha",
            pool_id="pool-alpha",
            executor="supervised",
            state="finished",
            outcome="quota_exhausted",
            start_commit=base_commit,
            end_commit=base_commit,
            signals={
                "todo": [
                    {"text": "Write a.txt", "done": True},
                    {"text": "Write b.txt", "done": False},
                ]
            },
            usage={},
            error=long_error,
            out_offset=0,
            err_offset=0,
            event_seq=0,
            created_at=in_seconds(-120),
            started_at=in_seconds(-115),
            finished_at=in_seconds(-100),
        )
        run2 = tx.insert(
            db.runs,
            id=new_id("run"),
            project_id=project["id"],
            objective_id=objective["id"],
            task_id=task["id"],
            kind="work",
            purpose="",
            seq=2,
            agent_id="alpha",
            pool_id="pool-alpha",
            executor="supervised",
            state="finished",
            outcome="interrupted",
            start_commit=base_commit,
            end_commit=base_commit,
            signals={},
            usage={},
            error="supervisor restarted during maintenance",
            out_offset=0,
            err_offset=0,
            event_seq=0,
            created_at=in_seconds(-80),
            started_at=in_seconds(-75),
            finished_at=in_seconds(-70),
        )
        # Checkpoint 1 has rich notes from run 1.
        tx.insert(
            db.checkpoints,
            id=new_id("chk"),
            task_id=task["id"],
            run_id=run1["id"],
            seq=1,
            commit_sha=base_commit,
            tree_sha=hub.tree_of(base_commit),
            parent_sha=base_commit,
            reason="run_end",
            stats={},
            progress={
                "done": ["created helper module"],
                "remaining": ["add edge-case tests", "first: a.txt exists"],
                "decisions": ["use atomic replace for writes"],
                "risks": ["avoid circular imports"],
            },
            created_at=in_seconds(-101),
        )
        # Checkpoint 2 simulates an interrupted run with untouched/empty Decisions and Risks.
        tx.insert(
            db.checkpoints,
            id=new_id("chk"),
            task_id=task["id"],
            run_id=run2["id"],
            seq=1,
            commit_sha=base_commit,
            tree_sha=hub.tree_of(base_commit),
            parent_sha=base_commit,
            reason="run_end",
            stats={},
            progress={
                "done": [],
                "remaining": ["second: b.txt exists"],
                "decisions": [],
                "risks": [],
            },
            created_at=in_seconds(-71),
        )
        # Verification shows `first` already passes, `second` fails.
        ver_run = tx.insert(
            db.runs,
            id=new_id("run"),
            project_id=project["id"],
            objective_id=objective["id"],
            task_id=task["id"],
            kind="verify",
            purpose="task",
            seq=1,
            executor="supervised",
            state="finished",
            outcome="completed",
            start_commit=base_commit,
            end_commit=base_commit,
            signals={},
            usage={},
            out_offset=0,
            err_offset=0,
            event_seq=0,
            created_at=in_seconds(-95),
            finished_at=in_seconds(-90),
        )
        tx.insert(
            db.verifications,
            id=new_id("ver"),
            objective_id=objective["id"],
            task_id=task["id"],
            run_id=ver_run["id"],
            purpose="task",
            commit_sha=base_commit,
            tree_sha=hub.tree_of(base_commit),
            passed=False,
            results=[
                {"id": "first", "run": "test -f a.txt", "passed": True, "output": ""},
                {"id": "second", "run": "test -f b.txt", "passed": False, "output": "missing b.txt"},
            ],
            created_at=in_seconds(-90),
        )
        run3 = tx.insert(
            db.runs,
            id=new_id("run"),
            project_id=project["id"],
            objective_id=objective["id"],
            task_id=task["id"],
            kind="work",
            purpose="",
            seq=3,
            agent_id="alpha",
            pool_id="pool-alpha",
            executor="supervised",
            state="created",
            start_commit=base_commit,
            end_commit=base_commit,
            signals={},
            usage={},
            out_offset=0,
            err_offset=0,
            event_seq=0,
            created_at=in_seconds(-10),
        )
        packet = handoff.build_packet(tx, hub, tx.get(db.tasks, task["id"]), run3)

    # Progress merged across checkpoints without losing checkpoint 1's notes; passed criterion dropped from remaining.
    progress = packet["claims"]["progress"]
    assert progress["done"] == ["created helper module"]
    assert progress["decisions"] == ["use atomic replace for writes"]
    assert progress["risks"] == ["avoid circular imports"]
    assert "add edge-case tests" in progress["remaining"]
    assert "second: b.txt exists" in progress["remaining"]
    assert "first: a.txt exists" not in progress["remaining"]

    # History has clipped error (<= 300 chars + omission suffix) and claims has last non-empty todo.
    assert len(packet["history"]) == 2
    assert packet["history"][0]["error"].startswith("Quota exhausted on primary window:")
    assert "chars omitted" in packet["history"][0]["error"]
    assert packet["history"][1]["error"] == "supervisor restarted during maintenance"
    assert packet["claims"]["todo"] == [
        {"text": "Write a.txt", "done": True},
        {"text": "Write b.txt", "done": False},
    ]

    # progress_file pre-fills Done, Remaining, Decisions, and Risks.
    pf = handoff.parse_progress(handoff.progress_file(packet))
    assert "first: a.txt exists" in pf["done"]
    assert "created helper module" in pf["done"]
    assert "second: b.txt exists" in pf["remaining"]
    assert "add edge-case tests" in pf["remaining"]
    assert "use atomic replace for writes" in pf["decisions"]
    assert "avoid circular imports" in pf["risks"]

    # Rendered brief lists already passing criteria, asks not to redo them, shows todo and stop reasons.
    brief = handoff.render(packet, [])
    assert "Already verified and passing: `first`" in brief
    assert "Do not redo already passing verified work" in brief
    assert "Focus on the remaining criteria: `second`" in brief
    assert "Stop reason: supervisor restarted during maintenance." in brief
    assert "Todo list from the previous agent:" in brief
    assert "- [x] Write a.txt" in brief
    assert "- [ ] Write b.txt" in brief


# -- 2. Antigravity error/resets_at parsing, unified classification, cross-provider handoff -------


def test_antigravity_error_parsing_and_resets_at_variants() -> None:
    adapter = Antigravity()

    # JSON with ISO resets_at
    iso_time = "2027-01-15T18:30:00Z"
    expected_iso = parse_iso(iso_time).timestamp()
    iso_payload = json.dumps(
        {"status": "RESOURCE_EXHAUSTED", "code": 429, "message": "Quota reached", "resets_at": iso_time}
    )
    sig = _digest(adapter, f"AGY_ERROR: {iso_payload}", stream="stderr")
    assert sig["limit"]["resets_at"] == pytest.approx(expected_iso)
    assert "Quota reached" in sig["limit"]["message"]

    # JSON with Unix timestamp (seconds and milliseconds)
    sig_sec = _digest(
        adapter,
        'AGY_ERROR: {"status": "RESOURCE_EXHAUSTED", "reset_time": 1800000000}',
        stream="stderr",
    )
    assert sig_sec["limit"]["resets_at"] == pytest.approx(1800000000.0)

    sig_ms = _digest(
        adapter,
        'AGY_ERROR: {"error": {"status": "RESOURCE_EXHAUSTED", "resetsAt": 1800000000000}}',
        stream="stderr",
    )
    assert sig_ms["limit"]["resets_at"] == pytest.approx(1800000000.0)

    # JSON with retry_after / reset_in / Google RPC retryDelay
    before = time.time()
    sig_retry = _digest(
        adapter,
        'AGY_ERROR: {"status": "RESOURCE_EXHAUSTED", "retry_after": 900}',
        stream="stderr",
    )
    assert before + 895 <= sig_retry["limit"]["resets_at"] <= time.time() + 905

    sig_rpc = _digest(
        adapter,
        'AGY_ERROR: {"error": {"status": "RESOURCE_EXHAUSTED", "details": [{"retryDelay": "15m"}]}}',
        stream="stderr",
    )
    assert before + 895 <= sig_rpc["limit"]["resets_at"] <= time.time() + 905

    # Plain text AGY_ERROR with ISO and reset_in
    sig_txt_iso = _digest(
        adapter,
        f"AGY_ERROR: RESOURCE_EXHAUSTED: daily limit reached, resets at {iso_time}",
        stream="stderr",
    )
    assert sig_txt_iso["limit"]["resets_at"] == pytest.approx(expected_iso)

    sig_txt_rel = _digest(
        adapter,
        "AGY_ERROR: Quota exceeded, reset_in=600s",
        stream="stderr",
    )
    assert before + 595 <= sig_txt_rel["limit"]["resets_at"] <= time.time() + 605

    # Failed result event with nested error and reset_in
    sig_result = _digest(
        adapter,
        {
            "event": "result",
            "result": {
                "status": "ERROR",
                "error": {"status": "RESOURCE_EXHAUSTED", "message": "Google AI limit hit", "reset_in": 1200},
            },
        },
        stream="stdout",
    )
    assert sig_result["final"]["ok"] is False
    assert before + 1195 <= sig_result["limit"]["resets_at"] <= time.time() + 1205

    # Auth and transient classification on AGY_ERROR
    assert "auth" in _digest(adapter, 'AGY_ERROR: {"status": "UNAUTHENTICATED", "code": 401}', stream="stderr")
    assert "transient" in _digest(adapter, 'AGY_ERROR: {"status": "UNAVAILABLE", "code": 503}', stream="stderr")


def test_unified_error_classification_across_adapters() -> None:
    assert classify("usage_limit_reached").kind == "limit"
    assert classify("usageLimitExceeded").kind == "limit"
    assert classify("QUOTA_EXHAUSTED: daily limit").kind == "limit"
    assert classify("out of quota").kind == "limit"
    assert classify("token has expired, login required").kind == "auth"
    assert classify("UNAUTHENTICATED: invalid credentials").kind == "auth"
    assert classify("DEADLINE_EXCEEDED: upstream timeout").kind == "transient"
    assert classify("429 Too Many Requests").kind == "transient"
    # Rate limit per minute stays transient, not subscription quota exhaustion.
    assert classify("Rate limit reached for tokens per min. Please try again in 2s").kind == "transient"

    # Claude Code extracts UTC reset clock time even without rate_limit_event.
    ended = {
        "type": "result",
        "subtype": "success",
        "is_error": True,
        "result": "You've hit your 5-hour limit · resets 12:44pm (UTC)",
    }
    claude_sig = _digest(ClaudeCode(), ended)
    assert claude_sig["limit"]["resets_at"] is not None
    assert datetime.fromtimestamp(claude_sig["limit"]["resets_at"], UTC).strftime("%H:%M") == "12:44"

    # Codex falls back to structured resets_at if message lacks "try again at".
    codex_sig = _digest(
        Codex(),
        {"type": "turn.failed", "error": {"message": "usage_limit_reached", "resets_at": 1800000000}},
    )
    assert codex_sig["limit"]["resets_at"] == pytest.approx(1800000000.0)


def test_antigravity_quota_limit_hands_off_to_other_provider_with_reported_reset(
    tmp_path: Path, database_url: str, user_repo: Path
) -> None:
    """Real Antigravity adapter hits AGY_ERROR with resets_at -> google-ai pool waits until reported reset
    -> task immediately transfers to an agent on another provider (anthropic/openai) and completes."""
    lab = Lab(tmp_path / "home", database_url, isolation="none")
    reset_dt = datetime.now(UTC).replace(microsecond=0) + timedelta(hours=2)
    reset_iso = iso(reset_dt)
    fake_agy = _script(
        tmp_path,
        "fake_agy.py",
        f"""
import json, pathlib, sys
pathlib.Path("a.txt").write_text("from agy\\n", encoding="utf-8")
pathlib.Path(".nexus/PROGRESS.md").write_text(
    "# Progress\\n\\n## Done\\n- wrote a.txt\\n\\n"
    "## Decisions\\n- keep a.txt simple\\n\\n## Risks\\n- b.txt still missing\\n",
    encoding="utf-8",
)
print(json.dumps({{"event": "init", "conversation_id": "conv-1", "model": "gemini-pro"}}), flush=True)
print(json.dumps({{"event": "step_update", "text": "Created a.txt before quota limit"}}), flush=True)
sys.stderr.write('AGY_ERROR: ' + json.dumps({{
    "status": "RESOURCE_EXHAUSTED",
    "code": 429,
    "message": "Google AI quota exhausted",
    "resets_at": {reset_iso!r},
}}) + "\\n")
sys.stderr.flush()
sys.exit(3)
""",
    )

    lab.nexus.add_pool("google-ai", "google", "Google AI")
    lab.nexus.add_agent(
        "antigravity",
        "antigravity",
        "google-ai",
        config={"executable": str(fake_agy)},
        priority=5,
    )
    # Second provider agent finishes b.txt.
    lab.agent("claude-mock", provider="anthropic", recipe="files", files={"t1": {"b.txt": "from claude\n"}}, priority=1)

    project = lab.nexus.add_project(user_repo)
    objective = lab.nexus.create_objective(project["id"], _simple_plan())
    objective = lab.until_objective(objective["id"], "acceptance")

    runs = lab.runs("work")
    assert [(r["agent_id"], r["outcome"]) for r in runs] == [
        ("antigravity", "quota_exhausted"),
        ("claude-mock", "completed"),
    ]
    with lab.store.read() as tx:
        google_pool = tx.get(db.pools, "google-ai")
    assert google_pool["state"] == "exhausted"
    assert google_pool["reset_source"] == "reported"
    assert google_pool["resets_at"] == reset_iso

    # Handoff to claude-mock preserved Antigravity's progress, stop reason, and passed criterion `first`.
    handoffs = lab.rows(db.handoffs)
    transfer_packet = handoffs[1]["packet"]
    assert {c["id"]: c["status"] for c in transfer_packet["criteria"]} == {"first": "passed", "second": "failed"}
    assert "Google AI quota exhausted" in transfer_packet["history"][0]["error"]
    assert "wrote a.txt" in transfer_packet["claims"]["progress"]["done"]
    assert "keep a.txt simple" in transfer_packet["claims"]["progress"]["decisions"]
    assert "b.txt still missing" in transfer_packet["claims"]["progress"]["risks"]

    hub = lab.nexus.hub(project["id"])
    assert hub.read_file(objective["head_commit"], "a.txt") == "from agy\n"
    assert hub.read_file(objective["head_commit"], "b.txt") == "from claude\n"


# -- 3. Progressive provider_error backoff, anti-loop guards, and selection batching --------------


def test_progressive_backoff_on_provider_error(lab: Lab, user_repo: Path) -> None:
    """Repeated provider_error outcomes on the same pool escalate backoff: 120s -> 300s -> 900s -> 900s."""
    lab.agent("alpha", provider="anthropic")
    project = lab.nexus.add_project(user_repo)
    objective = lab.nexus.create_objective(project["id"], _simple_plan())
    task = lab.task("t1")

    expected_delays = (120, 300, 900, 900)
    for seq, expected in enumerate(expected_delays, 1):
        with lab.store.write() as tx:
            run = tx.insert(
                db.runs,
                id=new_id("run"),
                project_id=project["id"],
                objective_id=objective["id"],
                task_id=task["id"],
                kind="work",
                purpose="",
                seq=seq,
                agent_id="alpha",
                pool_id="pool-alpha",
                executor="supervised",
                state="running",
                start_commit=objective["base_commit"],
                end_commit=objective["base_commit"],
                signals={},
                usage={},
                out_offset=0,
                err_offset=0,
                event_seq=0,
                created_at=now(),
                started_at=now(),
            )
            before = time.time()
            lab.engine.runs.close(tx, run, "provider_error", "503 Service Unavailable")
            pool = tx.get(db.pools, "pool-alpha")
            assert pool["state"] == "exhausted"
            assert pool["reset_source"] == "assumed"
            delay = parse_iso(pool["resets_at"]).timestamp() - before
            assert expected - 5 <= delay <= expected + 5, (seq, expected, delay)


def test_repeated_identical_check_failures_blocks_task(tmp_path: Path, database_url: str, user_repo: Path) -> None:
    """3 consecutive work runs that each modify code yet fail the exact same checks without criteria growth
    block the task with code `repeated_failure`."""
    lab = Lab(tmp_path / "home", database_url, isolation="none")
    counter = tmp_path / "counter.txt"
    fake_worker = _script(
        tmp_path,
        "fake_worker.py",
        f"""
import json, pathlib
counter = pathlib.Path({str(counter)!r})
n = int(counter.read_text()) + 1 if counter.exists() else 1
counter.write_text(str(n))
# Always creates a.txt (passes `first`) and changes a file every run (new commit), never creates b.txt (`second` fails).
pathlib.Path("a.txt").write_text(f"attempt {{n}}\\n", encoding="utf-8")
print(json.dumps({{"event": "init", "conversation_id": f"c-{{n}}"}}), flush=True)
print(json.dumps({{"event": "result", "result": {{"status": "SUCCESS", "response": f"tried {{n}}"}}}}), flush=True)
""",
    )
    lab.nexus.add_pool("google-ai", "google", "Google AI")
    lab.nexus.add_agent("worker", "antigravity", "google-ai", config={"executable": str(fake_worker)})

    project = lab.nexus.add_project(user_repo)
    lab.nexus.create_objective(project["id"], _simple_plan())
    approval = lab.run_until(lambda: lab.approval("blocked"))
    task = lab.task("t1")
    assert task["state"] == "blocked"
    assert task["note"] == {"code": "repeated_failure"}
    assert approval["detail"] == {"code": "repeated_failure"}
    runs = lab.runs("work")
    assert len(runs) == 3
    assert all(r["start_commit"] != r["end_commit"] for r in runs)


def test_four_consecutive_stalled_interruptions_without_commit_change_blocks_no_progress(
    lab: Lab, user_repo: Path
) -> None:
    """4 consecutive finished work runs with no commit change and stalled outcomes block with `no_progress`,
    whereas quota_exhausted runs do not trigger this guard."""
    lab.agent("alpha", provider="anthropic")
    project = lab.nexus.add_project(user_repo)
    objective = lab.nexus.create_objective(project["id"], _simple_plan())
    task = lab.task("t1")
    commit = objective["base_commit"]

    # First verify 4 quota_exhausted runs with unchanged commit do NOT block as no_progress.
    with lab.store.write() as tx:
        tx.update(db.tasks, task["id"], state="running", base_commit=commit, head_commit=commit)
        for seq in range(1, 5):
            tx.insert(
                db.runs,
                id=new_id("run"),
                project_id=project["id"],
                objective_id=objective["id"],
                task_id=task["id"],
                kind="work",
                purpose="",
                seq=seq,
                agent_id="alpha",
                pool_id="pool-alpha",
                executor="supervised",
                state="finished",
                outcome="quota_exhausted",
                start_commit=commit,
                end_commit=commit,
                signals={},
                usage={},
                out_offset=0,
                err_offset=0,
                event_seq=0,
                created_at=in_seconds(-100 + seq),
                finished_at=in_seconds(-100 + seq),
            )
        lab.engine._requeue(tx, tx.get(db.tasks, task["id"]), "quota_exhausted")
        assert tx.get(db.tasks, task["id"])["state"] == "ready"

    # Now record 4 consecutive stalled outcomes (interrupted, provider_error, handed_back, expired) with no commit diff.
    stalled = ("interrupted", "provider_error", "handed_back", "expired")
    with lab.store.write() as tx:
        for offset, outcome in enumerate(stalled, 5):
            tx.update(db.tasks, task["id"], state="running")
            tx.insert(
                db.runs,
                id=new_id("run"),
                project_id=project["id"],
                objective_id=objective["id"],
                task_id=task["id"],
                kind="work",
                purpose="",
                seq=offset,
                agent_id="alpha",
                pool_id="pool-alpha",
                executor="supervised",
                state="finished",
                outcome=outcome,
                start_commit=commit,
                end_commit=commit,
                signals={},
                usage={},
                out_offset=0,
                err_offset=0,
                event_seq=0,
                created_at=in_seconds(-50 + offset),
                finished_at=in_seconds(-50 + offset),
            )
            lab.engine._requeue(tx, tx.get(db.tasks, task["id"]), outcome)
            expected_state = "blocked" if offset == 8 else "ready"
            assert tx.get(db.tasks, task["id"])["state"] == expected_state
        blocked_task = tx.get(db.tasks, task["id"])
        assert blocked_task["note"] == {"code": "no_progress"}


def test_selection_choose_avoids_n_plus_one_queries_and_preserves_demotion(lab: Lab, user_repo: Path) -> None:
    for idx in range(8):
        lab.agent(f"agent-{idx}", priority=10 - idx)
    project = lab.nexus.add_project(user_repo)
    objective = lab.nexus.create_objective(project["id"], _simple_plan())
    task = lab.task("t1")
    commit = objective["base_commit"]

    # Record 2 failed attempts for top-priority agent-0 so it must be demoted.
    with lab.store.write() as tx:
        for seq in (1, 2):
            tx.insert(
                db.runs,
                id=new_id("run"),
                project_id=project["id"],
                objective_id=objective["id"],
                task_id=task["id"],
                kind="work",
                purpose="",
                seq=seq,
                agent_id="agent-0",
                pool_id="pool-agent-0",
                executor="supervised",
                state="finished",
                outcome="failed",
                start_commit=commit,
                end_commit=commit,
                signals={},
                usage={},
                out_offset=0,
                err_offset=0,
                event_seq=0,
                created_at=in_seconds(-20 + seq),
                finished_at=in_seconds(-20 + seq),
            )

    queries: list[str] = []

    def _count_query(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        if statement.lstrip().upper().startswith("SELECT"):
            queries.append(statement)

    sa_event.listen(lab.store.engine, "before_cursor_execute", _count_query)
    try:
        with lab.store.read() as tx:
            decision = selection.choose(tx, lab.config, tx.get(db.tasks, task["id"]), "work")
    finally:
        sa_event.remove(lab.store.engine, "before_cursor_execute", _count_query)

    assert decision.agent is not None
    assert decision.agent["id"] == "agent-1"
    by_id = {c.agent_id: c for c in decision.candidates}
    assert by_id["agent-0"].demoted is True
    assert by_id["agent-1"].demoted is False
    # Constant query count even with 8 eligible agents (previously 3+ queries per agent = 24+).
    assert len(queries) <= 8, f"Expected batched queries, saw {len(queries)}: {queries}"
