"""The loop that turns recorded intentions into effects, and what each result leads to.

Every step has the same shape: record what will happen, do it in a way that can be repeated,
record that it happened. There is no separate recovery procedure. After a crash the next tick
sees the recorded intention and carries on (tests/test_recovery.py kills the daemon at every
point between two effects).
"""

from __future__ import annotations

import fcntl
import logging
import os
import shutil
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from .. import db, messages
from ..db import Row, Tx
from ..faults import fault
from ..git import Hub, identity_of
from ..messages import label
from ..plan import slug
from ..runner.rundir import reap_children
from ..service import (
    EXTERNAL_LEASE,
    Nexus,
    add_followup,
    add_memory,
    as_suggested,
    install_plan,
    is_paused,
    record_work_run,
    run_refs,
)
from ..util import NexusError, clip, in_seconds, new_id, now, read_json
from . import handoff, prompts
from .chat import Answers
from .runs import FAILURES, Runs, checks_for
from .selection import Decision, authors, choose, overlaps
from .states import TASK_FINAL, move_objective, move_task, planning_answers, refs, request_approval

log = logging.getLogger("nexus.engine")

PROCESSES = (db.runs, db.chat_messages)
"""What has a directory and a workspace under its own id."""
MAX_REPAIRS = 2
MAX_REVIEW_ROUNDS = 3
MAX_WORKER_CRASHES = 3
STALLED_OUTCOMES = ("failed", "timeout", "provider_error", "interrupted", "handed_back", "expired")
"""Outcomes that, when repeated 4 times without any commit change, mean the task is stuck."""
SWEEP_INTERVAL = 30.0
PATIENCE = 2.0
"""Seconds a tick waits for what it has begun. In a large repository git needs longer, and then that goes on
beside the loop, so that a pause or another agent's limit does not have to wait for it."""
SLEEP = 60.0
LOCK_AGE = 60.0
ORPHAN_AGE = 3600.0  # a new project gets its row only after its history was copied
"""Git holds a lock in the hub for a fraction of a second. After this many seconds its process is dead."""


class AlreadyRunning(NexusError):
    pass


class Engine:
    def __init__(self, nexus: Nexus) -> None:
        self.nexus = nexus
        self.store = nexus.store
        self.config = nexus.config
        self.runs = Runs(nexus, self._finish)
        self.answers = Answers(self.runs)
        self.wake = threading.Event()
        self._errors: dict[str, str] = {}
        self.last_tick_at: str | None = None
        self._started = False
        self._swept = 0.0
        self._clock = time.time() - time.monotonic()
        self._threads = ThreadPoolExecutor(16, "nexus-run")
        self._jobs: dict[str, Future[None]] = {}  # what each of them works on: a run, or "sweep"

    # -- loop ------------------------------------------------------------------------------

    def run_forever(self, stop: threading.Event) -> None:
        """Work until `stop` is set. Running agents are left alone when this returns."""
        with open(self.config.home / "daemon.lock", "a+") as lock:
            for attempt in range(20):  # `daemon_running` holds the lock for a moment
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError as error:
                    if attempt == 19:
                        raise AlreadyRunning("NEXUS is already running with {home}", home=self.config.home) from error
                    time.sleep(0.05)
            lock.truncate(0)
            print(os.getpid(), file=lock, flush=True)  # for `nexus stop`
            unsubscribe = self.store.on_events(self.wake.set)
            try:
                while not stop.is_set():
                    self.wake.clear()
                    try:
                        self.tick()
                    except Exception:  # such as a database that is restarting
                        log.exception("tick failed")
                        stop.wait(2)
                    self.wake.wait(self.config.tick_interval)
            finally:
                unsubscribe()
                self._threads.shutdown()  # before the lock is gone, so that nobody else works on the same run

    def _notice_sleep(self) -> None:
        """The time of day jumps ahead when the computer has slept. Agents outside of NEXUS could not report then."""
        clock = time.time() - time.monotonic()
        if clock - self._clock > SLEEP:
            with self.store.write() as tx:
                for run in tx.find(db.runs, db.runs.c.state != "finished", db.runs.c.lease_until.is_not(None)):
                    tx.update(db.runs, run["id"], lease_until=in_seconds(EXTERNAL_LEASE))
        self._clock = clock  # not before: the database may need another moment to wake up

    def _forget_errors(self) -> None:
        """What failed before a restart may work now, and nobody else would take the note away. If not, it returns."""
        if not self._started:
            with self.store.write() as tx:
                for row in [*tx.find(db.tasks), *tx.find(db.objectives)]:
                    if (row["note"] or {}).get("code") == "engine_error":
                        self._note(tx, row, None, silent=True)
            self._started = True

    def tick(self) -> None:
        self._notice_sleep()
        self._forget_errors()
        reap_children()
        with self.store.read() as tx:
            runs = tx.find(db.runs, db.runs.c.state != "finished", order=db.runs.c.created_at)
            answers = self.answers.open(tx)
        self._beside(
            {x["id"]: (self.answers.advance, x) for x in answers} | {x["id"]: (self.runs.advance, x) for x in runs}
        )
        self._guard("pools", self._release_pools)
        with self.store.read() as tx:
            final = ("accepted", "cancelled")
            objectives = tx.find(db.objectives, db.objectives.c.state.not_in(final), order=db.objectives.c.created_at)
        for objective in objectives:
            if not objective["held"]:
                self._guard(objective["id"], self._advance_objective, objective)
        self._guard("dispatch", self._dispatch)
        if time.monotonic() - self._swept > SWEEP_INTERVAL:
            self._swept = time.monotonic()
            self._beside({"sweep": (self._sweep,)})
        live = {
            "pools",
            "dispatch",
            "sweep",
            *self._jobs,
            *(x["id"] for x in runs),
            *(x["id"] for x in answers),
            *(x["id"] for x in objectives),
        }
        for key in list(self._errors):
            if key not in live:
                self._errors.pop(key, None)
        self.last_tick_at = now()

    def _beside(self, work: dict[str, tuple[Any, ...]]) -> None:
        """Do this in threads, one for each name at a time, and wait a moment for the results."""
        fresh = []
        for what, (action, *args) in work.items():
            if what not in self._jobs:
                self._jobs[what] = self._threads.submit(self._guard, what, action, *args)
                fresh.append(self._jobs[what])
        wait(fresh, PATIENCE)
        for what, job in list(self._jobs.items()):
            if job.done():
                del self._jobs[what]
                job.result()  # what `_guard` could not record, such as a database that is gone

    def _guard(self, what: str, action: Callable[..., None], *args: Any) -> None:
        """One broken run or repository must not stop everything else. Failures are retried."""
        try:
            action(*args)
        except Exception as error:
            message = f"{type(error).__name__}: {error}"
            if self._errors.get(what) == message:  # report each problem once, not on every tick
                return
            self._errors[what] = message
            log.exception("%s failed", what)
            words = messages.error(error) if isinstance(error, NexusError) else message
            with self.store.write() as tx:
                run, row = self._concerned(tx, what)
                where = run_refs(run) if run else refs(tx, objective=row) if row else {}
                tx.event("engine.error", **where, what=what, error=clip(message, 1000))
                if row:
                    self._note(tx, row, {"code": "engine_error", "error": clip(words, 1000)}, silent=True)
            return
        if self._errors.pop(what, None):
            with self.store.write() as tx:
                _, row = self._concerned(tx, what)
                if row and (row["note"] or {}).get("code") == "engine_error":
                    self._note(tx, row, None, silent=True)

    def _concerned(self, tx: Tx, what: str) -> tuple[Row | None, Row | None]:
        """A run with that id, and the task or objective that does not move on because of a problem with it."""
        run = tx.maybe(db.runs, what)
        if run and run["task_id"]:
            return run, tx.get(db.tasks, run["task_id"])
        return run, tx.maybe(db.objectives, run["objective_id"] if run else what)

    def _sweep(self) -> None:
        """Remove what nobody needs any more: remains of a power failure, old output and old workspaces."""
        hub_paths = list(self.config.hubs.iterdir())
        asset_paths = list(self.config.assets.iterdir())
        run_paths = list(self.config.runs.iterdir())
        workspace_paths = list(self.config.workspaces.iterdir()) if not self.config.keep_workspaces else []
        with self.store.read() as tx:
            project_ids = {x["id"] for x in tx.all(select(db.projects.c.id))}
            objective_ids = {x["id"] for x in tx.all(select(db.objectives.c.id))}
            run_rows = tx.all(select(db.runs.c.id, db.runs.c.state, db.runs.c.kind, db.runs.c.task_id, db.runs.c.seq))
            chat_rows = tx.all(select(db.chat_messages.c.id, db.chat_messages.c.state))
            task_rows = tx.all(select(db.tasks.c.id, db.tasks.c.state))
        processes = {x["id"]: x["state"] for x in [*run_rows, *chat_rows]}
        known = project_ids | objective_ids | set(processes)
        unfinished_tasks = {x["id"] for x in task_rows if x["state"] not in TASK_FINAL}
        latest_work: dict[str, tuple[int, str]] = {}
        for row in run_rows:
            task_id = row["task_id"]
            if row["kind"] == "work" and task_id in unfinished_tasks:
                prev = latest_work.get(task_id)
                if prev is None or row["seq"] > prev[0]:
                    latest_work[task_id] = (row["seq"], row["id"])
        keep_workspaces = {run_id for _, run_id in latest_work.values()}

        for paths in (hub_paths, asset_paths, run_paths):
            for path in paths:
                if path.stem not in known and _age(path) > ORPHAN_AGE:
                    shutil.rmtree(path, ignore_errors=True)
        for hub in self.config.hubs.iterdir():
            for lock in [*hub.glob("*.lock"), *hub.glob("refs/**/*.lock"), *hub.glob("objects/*.lock")]:
                if _age(lock) > LOCK_AGE:
                    lock.unlink(missing_ok=True)
            Hub(hub).tidy()
        if self.config.keep_logs_days:
            cutoff = self.config.keep_logs_days * 86400
            for path in run_paths:
                if _age(path) > cutoff and processes.get(path.name) == "finished":
                    shutil.rmtree(path, ignore_errors=True)
        for path in workspace_paths:
            state = processes.get(path.name)
            if state is not None and (state != "finished" or path.name in keep_workspaces):
                continue
            shutil.rmtree(path, ignore_errors=True)

    # -- results of work -----------------------------------------------------------------------

    def _finish(self, run: Row, result: dict[str, Any]) -> None:
        {
            "work": self._finish_work,
            "verify": self._finish_verify,
            "review": self._finish_review,
            "plan": self._finish_plan,
        }[run["kind"]](run, result)
        fault("finish.recorded")

    def _finish_work(self, run: Row, result: dict[str, Any]) -> None:
        outcome, error = self.runs.outcome(run, result)
        # A workspace that was never handed to an agent holds nobody's work and may be half built.
        used = run["workspace"] and (
            run["state"] == "running" or (self.runs.directory(run).path / "spec.json").exists()
        )
        if used:
            self.runs.checkpoint(run, "run_end")
        fault("finish.checkpointed")
        progress = self.runs.read_progress(run) if used else {}
        with self.store.write() as tx:
            run = tx.get(db.runs, run["id"])
            if not self.runs.close(tx, run, outcome, error):
                return
            task = tx.get(db.tasks, run["task_id"])
            where = {"objective_id": run["objective_id"], "task_id": task["id"], "run_id": run["id"]}
            for kind, key in (("decision", "decisions"), ("risk", "risks")):
                for text in progress.get(key, [])[:20]:
                    add_memory(tx, run["project_id"], kind, text, run["agent_id"], **where)
            if task["state"] != "running":
                return  # cancelled in the meantime
            feedback = {k: v for k, v in task["feedback"].items() if k != "failing"}
            tx.update(db.tasks, task["id"], feedback=feedback, failures=task["failures"] + (outcome in FAILURES))
            task = tx.get(db.tasks, task["id"])
            changed = run["end_commit"] != run["start_commit"]
            if task["checks"] and (outcome == "completed" or changed):
                # Also after an interruption: the next agent should know what already works, and
                # if everything does, there is nothing left to hand off.
                move_task(tx, task, "verifying")
            elif outcome == "completed":
                self._accept_work(tx, task)
            else:
                self._requeue(tx, task, outcome)

    def _accept_work(self, tx: Tx, task: Row) -> None:
        """The checks (if any) pass. Next: an independent reviewer, or integration."""
        objective = tx.get(db.objectives, task["objective_id"])
        known = task["feedback"].get("conflicts", [])
        if left := handoff.unresolved_conflicts(self.nexus.hub(objective["project_id"]), task["head_commit"], known):
            self._requeue(tx, task, "conflict", feedback={**task["feedback"], "conflicts": left})
            return
        # Nothing in the files shows whether a choice between two versions was made. So somebody has to look at it.
        review = task["review"] or objective["autonomy"] == "manual" or bool(task["feedback"].get("choices"))
        move_task(tx, task, "reviewing" if review else "integrating")

    def _requeue(self, tx: Tx, task: Row, reason: str, **values: Any) -> None:
        """Back to the queue for another run, unless this is going nowhere."""
        r = db.runs.c
        recent = tx.find(
            db.runs, r.task_id == task["id"], r.kind == "work", r.state == "finished", order=r.seq.desc(), limit=4
        )
        # Being interrupted is not the task's fault, so only runs that had their chance count — unless
        # four consecutive stalled attempts leave the commit unchanged.
        idle3 = len(recent) >= 3 and all(
            x["start_commit"] == x["end_commit"] and x["outcome"] in ("completed", *FAILURES) for x in recent[:3]
        )
        stalled4 = len(recent) >= 4 and all(
            x["start_commit"] == x["end_commit"] and x["outcome"] in STALLED_OUTCOMES for x in recent[:4]
        )
        why = None
        if reason == "checks_tampered":
            why = reason  # nothing that is checked with them would mean anything
        elif [x["outcome"] for x in recent[:2]] == ["setup_failed"] * 2:
            why = "setup_broken"  # another agent would fail in the same way
        elif task["failures"] >= self.config.max_failures:
            why = "too_many_failures"
        elif task["continuations"] >= self.config.max_continuations:
            why = "too_many_continuations"
        elif idle3 or stalled4:
            why = "no_progress"
        elif _repeated_check_failure(tx, task, recent[:3]):
            why = "repeated_failure"
        if why:
            self._block(tx, task, why, **values)
        else:
            move_task(tx, task, "ready", note={"code": reason}, **values)

    def _block(self, tx: Tx, task: Row, code: str, **values: Any) -> None:
        move_task(tx, task, "blocked", note={"code": code}, **values)
        request_approval(
            tx, "blocked", f"task:{task['id']}", f"Task {task['key']} needs your help ({code})", {"code": code},
            **refs(tx, task=task),
        )  # fmt: skip

    # -- verification ------------------------------------------------------------------------

    def _start_verify(self, tx: Tx, objective: Row, task: Row | None, purpose: str, commit: str) -> bool:
        """Record a verification run. False if one is active or there is no free slot."""
        r = db.runs.c
        active = tx.find(db.runs, r.kind == "verify", r.state != "finished")
        task_id = task["id"] if task else None
        if len(active) >= self.config.max_parallel_checks:
            return False
        if any(x["task_id"] == task_id and x["objective_id"] == objective["id"] for x in active):
            return False
        run = tx.insert(
            db.runs, id=new_id("run"), project_id=objective["project_id"], objective_id=objective["id"],
            task_id=task_id,
            kind="verify", purpose=purpose, seq=1, executor="supervised", state="created", start_commit=commit,
            end_commit=commit, signals={}, usage={}, out_offset=0, err_offset=0, event_seq=0, created_at=now(),
        )  # fmt: skip
        tx.event("run.created", **run_refs(run), kind="verify", purpose=purpose, commit=commit)
        return True

    def _finish_verify(self, run: Row, result: dict[str, Any]) -> None:
        verdict = read_json(self.runs.directory(run).path / "result.json")
        with self.store.write() as tx:
            run = tx.get(db.runs, run["id"])
            task = tx.maybe(db.tasks, run["task_id"])
            objective = tx.get(db.objectives, run["objective_id"])
            if verdict is None:
                outcome, error = self.runs.outcome(run, result)
                stderr = self.runs.directory(run).stderr
                stderr_text = (
                    clip(stderr.read_text(errors="replace"), 1000, tail=True).strip() if stderr.exists() else ""
                )
                if self.runs.close(tx, run, outcome, stderr_text or error or "the check ended without a result"):
                    self._verify_without_verdict(tx, run, task, objective)
                return
            if not self.runs.close(tx, run, "completed", ""):
                return
            passed = all(r["passed"] for r in verdict["results"])
            tx.insert(
                db.verifications, id=new_id("ver"), objective_id=objective["id"], task_id=run["task_id"],
                run_id=run["id"],
                purpose=run["purpose"], commit_sha=verdict["commit"], tree_sha=verdict["tree"], passed=passed,
                results=verdict["results"], created_at=now(),
            )  # fmt: skip
            tx.event(
                "verification.finished", **run_refs(run), purpose=run["purpose"], passed=passed,
                commit=verdict["commit"], results={r["id"]: r["passed"] for r in verdict["results"]},
            )  # fmt: skip
            if run["purpose"] == "task" and task and task["state"] == "verifying":
                self._after_task_check(tx, task, passed)
            elif run["purpose"] == "merge" and task and task["state"] == "integrating" and not passed:
                failing = [{k: r[k] for k in ("id", "run", "output")} for r in verdict["results"] if not r["passed"]]
                feedback = {**task["feedback"], "failing": failing}
                tx.update(db.tasks, task["id"], failures=task["failures"] + 1)
                task = tx.get(db.tasks, task["id"])
                self._requeue(tx, task, "merge_failed", feedback=feedback, merge_parent=objective["head_commit"])
            elif run["purpose"] == "objective" and objective["state"] == "verifying":
                self._after_objective_check(tx, objective, verdict["results"], passed)

    def _verify_without_verdict(self, tx: Tx, run: Row, task: Row | None, objective: Row) -> None:
        """The check process itself broke. Try again, but not forever."""
        r = db.runs.c
        same = [r.kind == "verify", r.objective_id == objective["id"], r.start_commit == run["start_commit"]]
        broken = tx.find(db.runs, *same, r.state == "finished", r.outcome != "completed")
        if len(broken) < MAX_WORKER_CRASHES:
            return
        if task and task["state"] in ("verifying", "integrating"):
            self._block(tx, task, "checks_cannot_run")
        elif not task and objective["state"] == "verifying":
            self._block_objective(tx, objective, "checks_cannot_run", "verifying")

    def _after_task_check(self, tx: Tx, task: Row, passed: bool) -> None:
        r = db.runs.c
        last = tx.find(db.runs, r.task_id == task["id"], r.kind == "work", order=r.seq.desc(), limit=1)[0]
        finished = last["outcome"] == "completed"
        if passed:
            # An interrupted agent never said it was done. Passing checks can stand in for that
            # only if they cover every criterion.
            covered = bool(task["criteria"]) and all(c.get("check") for c in task["criteria"])
            if finished or covered:
                self._accept_work(tx, task)
            else:
                self._requeue(tx, task, last["outcome"])
            return
        if finished:
            tx.update(db.tasks, task["id"], failures=task["failures"] + 1)
            task = tx.get(db.tasks, task["id"])
        self._requeue(tx, task, "checks_failed" if finished else last["outcome"])

    # -- review ------------------------------------------------------------------------------

    def _advance_review(self, tx: Tx, objective: Row, task: Row) -> None:
        if is_paused(tx):
            return
        r, a, v = db.runs.c, db.approvals.c, db.reviews.c
        if tx.find(db.runs, r.task_id == task["id"], r.kind == "review", r.state != "finished"):
            return
        if tx.find(db.approvals, a.subject == f"task:{task['id']}", a.kind == "review", a.state == "pending"):
            return
        attempts = tx.find(db.runs, r.task_id == task["id"], r.kind == "review", r.start_commit == task["head_commit"])
        rejections = tx.find(db.reviews, v.task_id == task["id"], v.verdict == "request_changes")
        if objective["autonomy"] == "manual":
            why: str | None = "autonomy"
        elif sum(x["outcome"] in ("completed", *FAILURES) for x in attempts) >= 2:
            why = "reviewer_failed"
        elif len(rejections) >= MAX_REVIEW_ROUNDS:
            why = "disagreement"
        else:
            decision = choose(tx, self.config, task, "review", _failed(attempts))
            if decision.agent:
                if self._capacity(tx) > 0:
                    self._record_agent_run(tx, objective, task, "review", decision)
                return
            waiting = {c.reason for c in decision.candidates} & {"busy", "quota", "unavailable"}
            why = None if waiting else "no_independent_agent"
            if why is None:
                self._note(tx, task, decision.waiting_note())
        if why:
            request_approval(
                tx, "review", f"task:{task['id']}", f"Review task {task['key']}: {task['title']}", {"why": why},
                **refs(tx, task=task),
            )  # fmt: skip

    def _record_agent_run(self, tx: Tx, objective: Row, task: Row | None, kind: str, decision: Decision) -> None:
        assert decision.agent
        commit = task["head_commit"] if task else objective["base_commit"]
        run = tx.insert(
            db.runs, id=new_id("run"), project_id=objective["project_id"], objective_id=objective["id"],
            task_id=task["id"] if task else None, kind=kind, purpose="", seq=1, agent_id=decision.agent["id"],
            pool_id=decision.agent["pool_id"], executor="supervised", state="created", start_commit=commit,
            end_commit=commit, signals={}, usage={}, out_offset=0, err_offset=0, event_seq=0, created_at=now(),
        )  # fmt: skip
        tx.event("run.created", **run_refs(run), kind=kind, agent_id=run["agent_id"], candidates=decision.report())
        self._note(tx, task or objective, None, silent=True)  # it does not wait any more

    def _finish_review(self, run: Row, result: dict[str, Any]) -> None:
        outcome, error = self.runs.outcome(run, result)
        verdict = None
        if outcome == "completed":
            verdict = prompts.parse_review(run["signals"]["final"])
            if verdict is None:
                outcome, error = "failed", "the reviewer did not return a valid verdict"
        with self.store.write() as tx:
            if not self.runs.close(tx, run, outcome, error) or verdict is None:
                return
            task = tx.get(db.tasks, run["task_id"])
            if task["state"] != "reviewing" or task["head_commit"] != run["start_commit"]:
                return
            wrote = authors(tx, task["id"])
            if run["agent_id"] in wrote:  # cannot happen with `choose`, but a verdict must never rest on that alone
                tx.event("review.discarded", **run_refs(run), reviewer=run["agent_id"], why="author")
                return
            providers = tx.all(
                select(db.pools.c.provider)
                .join(db.agents, db.agents.c.pool_id == db.pools.c.id)
                .where(db.agents.c.id.in_(wrote))
            )
            own = tx.get(db.pools, run["pool_id"])["provider"]
            independence = "same_provider" if own in {p["provider"] for p in providers} else "other_provider"
            tx.insert(
                db.reviews, id=new_id("rev"), task_id=task["id"], run_id=run["id"], reviewer=run["agent_id"],
                independence=independence, commit_sha=run["start_commit"], created_at=now(), **verdict,
            )  # fmt: skip
            tx.event("review.finished", **run_refs(run), reviewer=run["agent_id"], verdict=verdict["verdict"])
            if verdict["verdict"] == "approve":
                move_task(tx, task, "integrating", feedback={**task["feedback"], "findings": []})
            else:
                self._requeue(
                    tx, task, "changes_requested", feedback={**task["feedback"], "findings": verdict["findings"]}
                )

    # -- planning ----------------------------------------------------------------------------

    def _advance_planning(self, tx: Tx, objective: Row) -> None:
        if is_paused(tx):
            return
        r = db.runs.c
        mine = tx.find(db.runs, r.objective_id == objective["id"], r.kind == "plan", order=r.created_at)
        if any(x["state"] != "finished" for x in mine):
            return
        # Attempts from before the user said "try again" are not held against the new ones.
        answers = planning_answers(tx, objective["id"])
        attempts = [x for x in mine if x["created_at"] > (answers[-1]["decided_at"] if answers else "")]
        if sum(x["outcome"] in ("completed", *FAILURES) for x in attempts) >= 3:
            self._block_objective(tx, objective, "planning_failed", "planning")
            return
        pseudo_task: Row = {"id": None, "needs": [], "pinned_agent": None}
        decision = choose(tx, self.config, pseudo_task, "plan", _failed(attempts))
        if not decision.agent:
            note = decision.waiting_note()
            self._note(tx, objective, {"code": "no_planner"} if note["code"] == "no_agent" else note)
            self._ask_for_budget(tx, decision, **refs(tx, objective=objective))
        elif self._capacity(tx) > 0:
            self._record_agent_run(tx, objective, None, "plan", decision)
        else:
            self._note(tx, objective, {"code": "capacity"})

    def _finish_plan(self, run: Row, result: dict[str, Any]) -> None:
        outcome, error = self.runs.outcome(run, result)
        tasks = None
        if outcome == "completed":
            try:
                tasks = prompts.parse_plan(run["signals"]["final"])
            except NexusError as problem:
                outcome, error = "failed", str(problem)
        with self.store.write() as tx:
            if not self.runs.close(tx, run, outcome, error) or tasks is None:
                return
            objective = tx.get(db.objectives, run["objective_id"])
            if objective["state"] == "planning":
                install_plan(tx, objective, as_suggested(tasks), planned_by=run["agent_id"])

    # -- objectives --------------------------------------------------------------------------

    def _current(self, tx: Tx, seen: Row) -> Row | None:
        """The objective, unless a command changed or paused it since the tick read it."""
        objective = tx.get(db.objectives, seen["id"])
        return objective if objective["state"] == seen["state"] and not objective["held"] else None

    def _advance_objective(self, objective: Row) -> None:
        match objective["state"]:
            case "planning":
                with self.store.write() as tx:
                    if current := self._current(tx, objective):
                        self._advance_planning(tx, current)
            case "active":
                self._advance_tasks(objective)
                self._integrate(objective["id"])
            case "verifying":
                with self.store.write() as tx:
                    if current := self._current(tx, objective):
                        self._start_verify(tx, current, None, "objective", current["head_commit"])
            case "acceptance":
                self._publish(objective)

    def _advance_tasks(self, objective: Row) -> None:
        with self.store.write() as tx:
            if not self._current(tx, objective):
                return
            t, d = db.tasks.c, db.task_deps
            tasks = tx.find(db.tasks, t.objective_id == objective["id"], order=(t.priority.desc(), t.created_at, t.key))
            states = {task["id"]: task["state"] for task in tasks}
            needs: dict[str, list[str]] = {}
            for edge in tx.all(select(d).where(d.c.task_id.in_(states))):
                needs.setdefault(edge["task_id"], []).append(edge["depends_on"])
            for task in tasks:
                if task["held"]:
                    continue
                if task["state"] == "pending" and all(states[n] == "done" for n in needs.get(task["id"], [])):
                    move_task(tx, task, "ready")
                elif task["state"] == "verifying":
                    self._start_verify(tx, objective, task, "task", task["head_commit"])
                elif task["state"] == "reviewing":
                    self._advance_review(tx, objective, task)
            if all(state in TASK_FINAL for state in states.values()):
                if "done" not in states.values():
                    move_objective(tx, objective, "cancelled")
                elif objective["checks"]:
                    move_objective(tx, objective, "verifying")
                else:
                    self._request_acceptance(tx, objective)

    def _after_objective_check(self, tx: Tx, objective: Row, results: list[dict[str, Any]], passed: bool) -> None:
        if passed:
            self._request_acceptance(tx, objective)
            return
        t = db.tasks.c
        repairs = tx.find(db.tasks, t.objective_id == objective["id"], t.key.like("fix-%"))
        if len(repairs) >= MAX_REPAIRS:
            self._block_objective(tx, objective, "final_checks_fail", "verifying")
            return
        failing = [r for r in results if not r["passed"]]
        outputs = (f"`{r['run']}`\n{clip(r['output'], 3000, tail=True)}" for r in failing)
        text = "\n\n".join([label("followup", "fix_text"), *outputs])
        add_followup(tx, objective, "fix", text, objective["checks"])
        move_objective(tx, objective, "active")

    def _block_objective(self, tx: Tx, objective: Row, code: str, resume_as: str) -> None:
        move_objective(tx, objective, "blocked")
        request_approval(
            tx, "blocked", f"objective:{objective['id']}", f"{objective['title']} needs your help ({code})",
            {"code": code, "resume_as": resume_as}, **refs(tx, objective=objective),
        )  # fmt: skip

    def _request_acceptance(self, tx: Tx, objective: Row) -> None:
        head = tx.get(db.objectives, objective["id"])["head_commit"]
        move_objective(tx, objective, "acceptance")
        request_approval(
            tx, "accept", f"objective:{objective['id']}", f"Accept the result of: {objective['title']}",
            {"commit": head, "branch": f"nexus/{slug(objective['title'])}"}, **refs(tx, objective=objective),
        )  # fmt: skip

    def _publish(self, objective: Row) -> None:
        """After acceptance: add the result to the user's repository as a new branch."""
        with self.store.read() as tx:
            if not self._current(tx, objective):
                return
            a = db.approvals.c
            newest = tx.find(
                db.approvals, a.subject == f"objective:{objective['id']}", a.kind == "accept",
                order=a.created_at.desc(),
                limit=1,
            )  # fmt: skip
            project = tx.get(db.projects, objective["project_id"])
        if not newest or newest[0]["state"] != "approved":
            return
        # If this fails, it is retried later. It is never taken for success.
        hub, wanted = self.nexus.hub(project["id"]), newest[0]["detail"]["branch"]
        branch = hub.publish(Path(project["repo_path"]), objective["head_commit"], wanted)
        fault("accept.published")
        with self.store.write() as tx:
            move_objective(tx, objective, "accepted", published_branch=branch)

    # -- integration -------------------------------------------------------------------------

    def _integrate(self, objective_id: str) -> None:
        """Land at most one finished task per tick. One at a time means nobody merges into a moving target."""
        with self.store.read() as tx:
            objective = tx.get(db.objectives, objective_id)
        if objective["state"] != "active":
            return
        hub, head = self.nexus.hub(objective["project_id"]), objective["head_commit"]
        ref = f"refs/nexus/objectives/{objective_id}/head"
        actual = hub.ref(ref)
        if actual is None:
            hub.set_ref(ref, head)
        elif actual != head:
            self._explain_moved_ref(objective, hub, ref, actual)
            return
        with self.store.read() as tx:
            t = db.tasks.c
            queue = tx.find(
                db.tasks, t.objective_id == objective_id, t.state == "integrating", t.held.is_(False),
                order=(t.updated_at, t.id), limit=1,
            )  # fmt: skip
            if not queue:
                return
            task, r = queue[0], db.runs.c
            if tx.find(db.runs, r.task_id == task["id"], r.kind == "verify", r.state != "finished"):
                return  # the merge candidate is being checked
            checks = checks_for(tx, objective, task, "merge")

        merge = hub.merge(head, task["head_commit"])
        if merge.conflicts:
            # Git marks a conflict inside of a text. For a picture or a deleted file somebody has to choose.
            marked = handoff.unresolved_conflicts(hub, merge.tree, merge.conflicts)
            choices = handoff.choices(hub, set(merge.conflicts) - set(marked), task["head_commit"], head)
            with self.store.write() as tx:
                tx.event("integration.conflict", **refs(tx, task=task), files=merge.conflicts, head=head)
                feedback = {**task["feedback"], "conflicts": marked, "choices": choices}
                self._requeue(tx, task, "conflict", feedback=feedback, merge_parent=head)
            return
        if checks and not self._already_verified(merge.tree, checks, objective_id):
            # A fixed date makes the commit id depend on the content only, so repeating this step adds nothing.
            message, when = f"merge candidate for {task['key']}", "1970-01-01T00:00:00Z"
            candidate = hub.commit(merge.tree, [head, task["head_commit"]], message, when=when)
            hub.set_ref(f"refs/nexus/candidates/{task['id']}", candidate)
            with self.store.write() as tx:
                self._start_verify(tx, objective, task, "merge", candidate)
            return
        if merge.tree == hub.tree_of(head):  # nothing to add, for example a pure investigation
            self._record_landing(objective, task, head)
            return
        with self.store.read() as tx:
            repo = Path(tx.get(db.projects, objective["project_id"])["repo_path"])
        commit = hub.commit(merge.tree, [head], task["title"], identity_of(repo))
        with self.store.write() as tx:  # announce first, so that a crash after the next line is explicable
            tx.connection.execute(db.tasks.update().where(db.tasks.c.id == task["id"]).values(result_commit=commit))
        hub.set_ref(ref, commit, expected=head)
        fault("integrate.ref_updated")
        self._record_landing(objective, task, commit)

    def _explain_moved_ref(self, objective: Row, hub: Hub, ref: str, actual: str) -> None:
        """The daemon died between moving the ref and recording it. The task had announced the commit."""
        with self.store.read() as tx:
            t = db.tasks.c
            announced = tx.find(db.tasks, t.objective_id == objective["id"], t.result_commit == actual)
        if not announced:
            raise NexusError("{ref} is at {commit}, which no task announced", ref=ref, commit=actual)
        if announced[0]["state"] == "integrating":
            self._record_landing(objective, announced[0], actual)
        else:  # cancelled before the landing was recorded
            hub.set_ref(ref, objective["head_commit"], expected=actual)

    def _already_verified(self, tree: str, checks: list[dict[str, Any]], objective_id: str) -> bool:
        """Whether these exact files passed all of these commands before."""
        with self.store.read() as tx:
            v = db.verifications.c
            rows = tx.find(db.verifications, v.tree_sha == tree, v.objective_id == objective_id, v.passed)
        passed = {r["run"] for row in rows for r in row["results"]}
        return {c["run"] for c in checks} <= passed

    def _record_landing(self, objective: Row, task: Row, commit: str) -> None:
        with self.store.write() as tx:
            move_task(tx, task, "done", result_commit=commit, feedback={})
            tx.update(db.objectives, objective["id"], head_commit=commit)
            tx.event("integration.landed", **refs(tx, task=task), commit=commit)
        fault("integrate.recorded")

    # -- dispatching work --------------------------------------------------------------------

    def _capacity(self, tx: Tx) -> int:
        r = db.runs.c
        busy = tx.scalar(
            select(func.count()).select_from(db.runs).where(
                r.state != "finished", r.agent_id.is_not(None), r.executor == "supervised"
            )
        )  # fmt: skip
        return self.config.max_parallel_runs - int(busy)

    def _dispatch(self) -> None:
        started = False
        with self.store.write() as tx:
            if is_paused(tx):
                return
            t, o = db.tasks.c, db.objectives.c
            ready = tx.all(
                select(db.tasks)
                .join(db.objectives, o.id == t.objective_id)
                .where(t.state == "ready", t.held.is_(False), o.state == "active", o.held.is_(False))
                .order_by(t.priority.desc(), t.created_at, t.key)
            )
            for task in ready:
                objective = tx.get(db.objectives, task["objective_id"])
                working = ("running", "verifying", "reviewing", "integrating")
                others = tx.find(db.tasks, t.objective_id == objective["id"], t.state.in_(working))
                if rival := next((x for x in others if overlaps(task["paths"], x["paths"])), None):
                    self._note(tx, task, {"code": "scope", "task": rival["key"]})
                    continue
                if self._capacity(tx) <= 0:
                    self._note(tx, task, {"code": "capacity"})
                    continue
                decision = choose(tx, self.config, task, "work")
                if decision.agent:
                    record_work_run(tx, objective, task, decision.agent, decision.report())
                    started = True
                    continue
                self._note(tx, task, decision.waiting_note())
                self._ask_for_budget(tx, decision, **refs(tx, task=task))
        if started:
            fault("launch.recorded")

    def _ask_for_budget(self, tx: Tx, decision: Decision, **where: Any) -> None:
        """If only paid agents could help, ask. Never start them without an answer."""
        if decision.waiting_note()["code"] != "needs_authorization":
            return
        paid = next(c for c in decision.candidates if c.reason == "needs_authorization")
        pool = tx.get(db.pools, tx.get(db.agents, paid.agent_id)["pool_id"])
        a = db.approvals.c
        if tx.find(db.approvals, a.subject == f"pool:{pool['id']}", a.state == "rejected"):
            return
        request_approval(
            tx, "spend", f"pool:{pool['id']}", f"Allow paid API usage of {pool['label']}, up to $5",
            {"pool_id": pool["id"], "usd": 5.0, "spent_usd": pool["spent_usd"]}, **where,
        )  # fmt: skip

    def _note(self, tx: Tx, row: Row, note: dict[str, Any] | None, silent: bool = False) -> None:
        """Say why a task or an objective waits. Not a change of the row itself, so `updated_at` stays."""
        if row["note"] == note:
            return
        table = db.tasks if "objective_id" in row else db.objectives
        tx.connection.execute(table.update().where(table.c.id == row["id"]).values(note=note))
        if note and not silent:
            where = refs(tx, task=row) if table is db.tasks else refs(tx, objective=row)
            tx.event("task.waiting" if table is db.tasks else "objective.waiting", **where, **note)

    def _release_pools(self) -> None:
        with self.store.write() as tx:
            p = db.pools.c
            for pool in tx.find(db.pools, p.state == "exhausted", p.resets_at < now()):
                tx.update(db.pools, pool["id"], state="available", reason=None, resets_at=None, reset_source=None)
                tx.event("pool.available", pool_id=pool["id"], why="the limit has reset")


def _age(path: Path) -> float:
    """In seconds. Nothing for what has gone since it was listed."""
    try:
        return time.time() - path.stat().st_mtime
    except FileNotFoundError:
        return 0.0


def _repeated_check_failure(tx: Tx, task: Row, recent: list[Row]) -> bool:
    """Whether 3 consecutive finished work runs ended with identical failing check IDs and no criteria growth."""
    if len(recent) < 3:
        return False
    chron = list(reversed(recent[:3]))
    v = db.verifications.c
    vers = tx.find(db.verifications, v.task_id == task["id"], v.purpose == "task", order=v.created_at)
    if len(vers) < 3:
        return False
    matched: list[Row] = []
    used_ids: set[str] = set()
    for idx, run in enumerate(chron):
        after = run["finished_at"] or run["created_at"]
        before = chron[idx + 1]["created_at"] if idx + 1 < len(chron) else None
        found = None
        for ver in vers:
            if ver["id"] in used_ids or ver["commit_sha"] != run["end_commit"]:
                continue
            if ver["created_at"] < after:
                continue
            if before is not None and ver["created_at"] > before:
                continue
            found = ver
        if found is None:
            return False
        used_ids.add(found["id"])
        matched.append(found)
    failing_sets = [frozenset(r["id"] for r in ver["results"] if not r["passed"]) for ver in matched]
    if not failing_sets[0] or not (failing_sets[0] == failing_sets[1] == failing_sets[2]):
        return False
    passed_counts = [_passed_criteria_count(task, ver) for ver in matched]
    return passed_counts[1] <= passed_counts[0] and passed_counts[2] <= passed_counts[1]


def _passed_criteria_count(task: Row, verification: Row) -> int:
    results = {r["id"]: bool(r.get("passed")) for r in verification.get("results", [])}
    if task["criteria"]:
        return sum(1 for c in task["criteria"] if c.get("check") and results.get(c["check"]) is True)
    return sum(1 for ok in results.values() if ok)


def _failed(attempts: list[Row]) -> set[str]:
    return {run["agent_id"] for run in attempts if run["outcome"] in FAILURES}


def daemon_running(home: Path) -> bool:
    try:
        with open(home / "daemon.lock", "rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return False
    except FileNotFoundError:
        return False
    except BlockingIOError:
        return True
