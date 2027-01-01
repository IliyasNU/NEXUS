"""Agent processes: start them, follow them, save their work, and record how they ended.

What a finished run means for its task is not decided here (see engine.py).
"""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable
from datetime import UTC
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from .. import db, isolation
from ..agents.base import Adapter, Job, base_environment, fold
from ..agents.registry import ADAPTERS, adapter_for
from ..db import Row, Tx
from ..faults import fault
from ..runner.rundir import RunDir, Spec
from ..service import EXTERNAL_LEASE, Nexus, record_quota, run_refs, stop_runs
from ..util import NexusError, age_seconds, clip, from_epoch, in_seconds, iso, new_id, now, parse_iso, write_json
from . import handoff, prompts, verify_worker
from .states import planning_answers

FAILURES = ("failed", "timeout", "setup_failed")
"""Outcomes that say something about the attempt itself, not about quota, sign-in or restarts."""
PROVIDER_BACKOFF = (120, 300, 900)
"""Progressive backoff in seconds for repeated provider_error outcomes on the same pool within an hour."""
PROVIDER_BACKOFF_WINDOW = 3600.0
INTENT_OUTCOME = {
    "pause": "paused",
    "cancel": "cancelled",
    "reassign": "reassigned",
    "quota": "quota_exhausted",
    "simulated_quota": "quota_exhausted",
    "billing": "billing_blocked",
}
DRILL = "a drill, the limit was not used up"
LIMIT_GRACE = 15.0
"""Seconds a CLI may keep running after reporting that its limit is reached. Some wait for hours."""


class CannotLaunch(NexusError):
    """The agent's CLI cannot be started. The agent is at fault, not the task."""


class Runs:
    def __init__(self, nexus: Nexus, finish: Callable[[Row, dict[str, Any]], None]) -> None:
        self.nexus = nexus
        self.store = nexus.store
        self.config = nexus.config
        self._finish = finish
        self._checked: dict[str, float] = {}  # run id -> time of the last checkpoint attempt

    def directory(self, run: Row) -> RunDir:
        return RunDir(self.config.runs / run["id"])

    def advance(self, run: Row) -> None:
        if run["state"] == "created":
            self._launch(run)
        elif run["executor"] == "external":
            self._observe_external(run)
        else:
            self._observe(run)

    def _launch(self, run: Row) -> None:
        """Start a recorded run. Safe to repeat after a crash at any point."""
        directory = self.directory(run)
        if not (directory.path / "spec.json").exists():
            # Without a spec no supervisor can ever have been started for this run.
            if run["stop_intent"]:
                self._finish(run, {"reason": "cancelled"})
                return
            try:
                spec, stdin = self._prepare(run, directory)
            except CannotLaunch as error:
                self._finish(run, {"reason": "spawn_failed", "detail": str(error)})
                return
            except handoff.ChecksTampered as error:
                self._finish(run, {"reason": "checks_tampered", "detail": str(error)})
                return
            if spec is None:
                return  # an external agent takes it from here
            directory.prepare(spec, stdin)
        fault("launch.workspace_ready")
        if run["stop_intent"]:
            directory.request_stop(run["stop_intent"])
        directory.launch()
        fault("launch.spawned")
        if not directory.wait_claimed():
            raise NexusError("the supervisor process did not start")
        with self.store.write() as tx:
            if tx.get(db.runs, run["id"])["state"] == "created":
                tx.update(db.runs, run["id"], state="running", started_at=now())
                tx.event("run.started", **run_refs(run), kind=run["kind"], agent_id=run["agent_id"])

    def _prepare(self, run: Row, directory: RunDir) -> tuple[Spec | None, str | None]:
        if run["kind"] == "verify":
            return self._prepare_verify(run, directory), None
        with self.store.read() as tx:
            objective = tx.get(db.objectives, run["objective_id"])
            project = tx.get(db.projects, run["project_id"])
            agent = tx.get(db.agents, run["agent_id"])
            pool = tx.get(db.pools, run["pool_id"])
            task = tx.maybe(db.tasks, run["task_id"])
        hub = self.nexus.hub(project["id"])
        workspace = self.config.workspaces / run["id"]
        tree = None  # the files of the start commit, unless other work has to be merged first
        if run["kind"] == "work" and task and task["merge_parent"]:
            tree = hub.merge(run["start_commit"], task["merge_parent"]).tree
        put_back: list[str] = []
        if run["kind"] == "review" and task:
            tree, put_back = handoff.for_reviewer(hub, task["base_commit"], run["start_commit"])
        hub.create_workspace(run["start_commit"], workspace, tree)
        handoff.place_check_files(workspace, self.nexus.assets(objective["id"]), objective["protected"])

        schema = None
        if run["kind"] == "plan":
            context: dict[str, Any] = {"kind": "plan"}
            prepared = project["settings"].get("setup", [])
            brief, schema = prompts.planning(objective, prepared, *self._planning_so_far(run)), prompts.PLAN_SCHEMA
        else:
            assert task
            context = self._packet(run, task)
            if run["kind"] == "review":
                diff = hub.diff(context["workspace"]["base_commit"], run["start_commit"])
                brief, schema = prompts.review(context, diff, put_back), prompts.REVIEW_SCHEMA
            else:
                brief = handoff.render(context, sorted(objective["protected"]))
        handoff.write_private_files(workspace, context, brief)
        with self.store.write() as tx:
            values: dict[str, Any] = {"workspace": str(workspace)}
            if run["executor"] == "external":
                values.update(state="running", started_at=now(), lease_until=self._lease(agent))
                tx.event("run.started", **run_refs(run), kind=run["kind"], agent_id=run["agent_id"])
            tx.update(db.runs, run["id"], **values)
        if run["executor"] == "external":
            return None, None

        adapter = adapter_for(agent["adapter"], agent["config"])
        settings = project["settings"]
        setup, checks = settings.get("setup", []), [c["run"] for c in (task or {}).get("checks", [])]
        job = Job(
            kind=run["kind"],
            workspace=workspace,
            run_dir=directory.path,
            prompt=brief,
            schema=schema,
            # The setup and the task's checks run in any case, so the agent may try them as well.
            commands=[*settings.get("commands", []), *setup, *checks],
            billing=pool["billing"],
            budget_usd=pool["authorized_usd"] - pool["spent_usd"] if pool["billing"] == "api" else None,
            isolated=isolation.enabled(self.config.isolation),
        )
        try:
            launch = adapter.launch(job)
        except NexusError as error:
            raise CannotLaunch(str(error)) from error
        wrap = self.sandbox(workspace, adapter)
        spec = Spec(
            run_id=run["id"],
            argv=[*wrap, *launch.argv],
            cwd=str(workspace),
            env=launch.env,
            setup=[[*wrap, "/bin/bash", "-c", command] for command in setup] if run["kind"] == "work" else [],
            # Changes made so far may be what breaks it, and then only an agent can repair that.
            setup_required=not task or (run["start_commit"] == task["base_commit"] and not task["merge_parent"]),
            timeout=self.config.run_timeout,
            idle_timeout=self.config.idle_timeout,
            grace=self.config.stop_grace,
            stop_signal=launch.stop_signal,
        )
        return spec, launch.stdin

    def _packet(self, run: Row, task: Row) -> dict[str, Any]:
        """Build the packet. For work it is stored first: the agent gets exactly what the history shows."""
        with self.store.write() as tx:
            known = tx.find(db.handoffs, db.handoffs.c.to_run_id == run["id"])
            if known:
                return dict(known[0]["packet"])
            packet = handoff.build_packet(tx, self.nexus.hub(run["project_id"]), task, run)
            if run["kind"] != "work":
                return packet
            r = db.runs.c
            ended = [r.task_id == run["task_id"], r.kind == "work", r.state == "finished"]
            previous = tx.find(db.runs, *ended, order=r.seq.desc(), limit=1)
            reason = previous[0]["outcome"] if previous else "start"
            tx.insert(
                db.handoffs, id=new_id("hnd"), task_id=run["task_id"],
                from_run_id=previous[0]["id"] if previous else None,
                to_run_id=run["id"], reason=reason, commit_sha=run["start_commit"], packet=packet,
                sha256=handoff.digest(packet), created_at=now(),
            )  # fmt: skip
            if previous:
                tx.event(
                    "handoff.created", **run_refs(run), reason=reason, from_agent=previous[0]["agent_id"],
                    to_agent=run["agent_id"], commit=run["start_commit"],
                )  # fmt: skip
            return packet

    def _planning_so_far(self, run: Row) -> tuple[str, list[Row]]:
        """What was wrong with the last attempt, and what the user has answered so far."""
        with self.store.read() as tx:
            r = db.runs.c
            conditions = [r.objective_id == run["objective_id"], r.kind == "plan", r.state == "finished"]
            previous = tx.find(db.runs, *conditions, order=r.created_at.desc(), limit=1)
            answers = planning_answers(tx, run["objective_id"])
        return (previous[0]["error"] or "" if previous and previous[0]["outcome"] == "failed" else ""), answers

    def _prepare_verify(self, run: Row, directory: RunDir) -> Spec:
        with self.store.read() as tx:
            objective = tx.get(db.objectives, run["objective_id"])
            project = tx.get(db.projects, run["project_id"])
            checks = checks_for(tx, objective, tx.maybe(db.tasks, run["task_id"]), run["purpose"])
        directory.path.mkdir(parents=True, exist_ok=True, mode=0o700)
        tree = self.config.workspaces / run["id"]
        environment = {**base_environment(), "PYTHONDONTWRITEBYTECODE": "1", "CI": "1"}
        job = {
            "hub": str(self.nexus.hub(project["id"]).path),
            "commit": run["start_commit"],
            "tree": str(tree),
            "assets": str(self.nexus.assets(objective["id"])),
            "protected": objective["protected"],
            "setup": project["settings"].get("setup", []),
            "checks": checks,
            "env": environment,
            # The checks execute code written by agents, so they get the same sandbox.
            "wrap": self.sandbox(tree),
            "result": str(directory.path / "result.json"),
        }
        write_json(directory.path / "job.json", job)
        total = sum(c["timeout"] for c in checks) + 900 * len(job["setup"]) + 120
        argv = [sys.executable, "-I", verify_worker.__file__, str(directory.path / "job.json")]
        return Spec(run["id"], argv, str(directory.path), environment, timeout=total)

    def sandbox(self, workspace: Path, adapter: Adapter | None = None) -> list[str]:
        if not isolation.enabled(self.config.isolation):
            return []
        own, extra = (adapter.state_paths(), adapter.config.get("writable", [])) if adapter else ([], [])
        visible = {*own, *extra, *(adapter.config_paths() if adapter else [])}
        private = {
            path
            for cls in ADAPTERS.values()
            for path in (*cls.usual_paths, *cls().state_paths(), *cls().config_paths())
        }
        return isolation.prefix(
            home=self.config.home,
            writable=[workspace],
            state_paths=own,
            hidden=sorted(private - visible),
            extra=extra,
        )

    def _lease(self, agent: Row) -> str | None:
        # A person has no deadline. A program that stops reporting has probably gone away.
        return None if agent["adapter"] == "manual" else in_seconds(EXTERNAL_LEASE)

    # -- following a run ---------------------------------------------------------------------

    def _observe(self, run: Row) -> None:
        directory = self.directory(run)
        # Look at the process before reading its output: what it wrote before ending is then complete.
        alive = directory.alive()
        result = directory.result()
        run = self._ingest(run, directory, final=result is not None or not alive)
        if result is None and not alive:
            result = directory.result()  # it may have been written between the two looks
            if result is None:
                directory.kill_leftovers(run["id"])
                result = {"reason": "lost", "detail": "the supervisor process disappeared"}
        if result is not None:
            self._finish(run, result)
            return
        self._police(run, directory)
        self._checkpoint_regularly(run)

    def _checkpoint_regularly(self, run: Row) -> None:
        last = self._checked.setdefault(run["id"], time.monotonic())
        if run["kind"] == "work" and time.monotonic() - last >= self.config.checkpoint_interval:
            self._checked[run["id"]] = time.monotonic()
            self.checkpoint(run, "interval")

    def _ingest(self, run: Row, directory: RunDir, final: bool) -> Row:
        """Move new output into the database. Offset and events commit together: nothing is read twice."""
        if run["kind"] == "verify":
            return run
        with self.store.read() as tx:
            agent = tx.get(db.agents, run["agent_id"])
        adapter = adapter_for(agent["adapter"], agent["config"])
        for stream, column in (("stdout", "out_offset"), ("stderr", "err_offset")):
            while True:
                lines, offset = directory.read_lines(stream, run[column], final)
                if offset == run[column]:
                    break
                events = [event for line in lines for event in adapter.parse(stream, line)]
                signals, seq, at = dict(run["signals"]), run["event_seq"], now()
                with self.store.write() as tx:
                    for event in events:
                        fold(signals, event, at)
                        if event.kind == "quota":
                            record_quota(tx, run["pool_id"], [window_of(w) for w in event.data.get("windows", [])])
                        if event.kind != "quota" or event.text:
                            seq += 1
                            text, data = clip(event.text, 8000), _small(event.data)
                            tx.insert(
                                db.run_events, run_id=run["id"], seq=seq, ts=at, kind=event.kind, text=text, data=data
                            )
                    values = {
                        column: offset,
                        "event_seq": seq,
                        "signals": signals,
                        "session_ref": signals.get("session"),
                    }
                    tx.update(db.runs, run["id"], **values)
                run = {**run, **values}
                fault("ingest.committed")
        return run

    def _police(self, run: Row, directory: RunDir) -> None:
        """Stop a run that was asked to stop, that is out of quota, or that would cost money."""
        intent, signals = run["stop_intent"], run["signals"]
        if not intent and run["agent_id"]:
            if signals.get("billing") and not self._may_spend(run):
                intent = "billing"
            elif (limit := signals.get("limit")) and age_seconds(limit["at"]) > LIMIT_GRACE:
                intent = "quota"
            if intent:
                with self.store.write() as tx:
                    tx.update(db.runs, run["id"], stop_intent=intent)
                    tx.event("run.stopping", **run_refs(run), intent=intent)
        if intent:
            directory.request_stop(intent)

    def _may_spend(self, run: Row) -> bool:
        with self.store.read() as tx:
            return bool(tx.get(db.pools, run["pool_id"])["billing"] == "api")

    def _observe_external(self, run: Row) -> None:
        with self.store.write() as tx:
            run = tx.get(db.runs, run["id"])  # a report or a submission may have arrived since the tick read it
            late = run["lease_until"] and run["lease_until"] < now()
            if late and not (run["signals"].get("final") or run["stop_intent"] or run["signals"].get("expired")):
                # Recorded before anything else happens, so that no answer is accepted and then thrown away.
                run["signals"] = {**run["signals"], "expired": True}
                tx.update(db.runs, run["id"], signals=run["signals"])
        final = run["signals"].get("final")
        if final:
            self._finish(run, {"reason": "exited", "exit_code": 0 if final["ok"] else 1})
        elif run["stop_intent"]:
            self._finish(run, {"reason": "cancelled"})
        elif run["signals"].get("expired"):
            fault("lease.expired")
            self._finish(run, {"reason": "expired"})
        else:
            self._checkpoint_regularly(run)

    def checkpoint(self, run: Row, reason: str) -> None:
        """Snapshot the workspace into the hub, if anything changed since the last snapshot."""
        workspace = Path(run["workspace"])
        if workspace.is_symlink() or not workspace.is_dir():  # without a sandbox an agent can replace it
            return
        hub = self.nexus.hub(run["project_id"])
        directory = self.directory(run).path
        directory.mkdir(parents=True, exist_ok=True)
        with self.store.read() as tx:
            task = tx.get(db.tasks, run["task_id"])
            protected = list(tx.get(db.objectives, run["objective_id"])["protected"])
        c = db.checkpoints.c
        with self.store.read() as tx:
            first = tx.find(db.checkpoints, c.run_id == run["id"], order=c.seq, limit=1)
            earlier = tx.find(db.checkpoints, c.run_id == run["id"], order=c.seq.desc(), limit=1)
        # What the workspace was built from. After a merge it holds files of the other side too, and
        # those have to be known to the snapshot: untracked, an ignore rule would silently delete them.
        merged_with = task["merge_parent"]
        if first and not merged_with:  # the first checkpoint of this run records it as a second parent
            merged_with = next(iter(hub.parents(first[0]["commit_sha"])[1:]), None)
        seed = hub.merge(run["start_commit"], merged_with).tree if merged_with else run["start_commit"]
        absorbed: list[str] = []
        if reason == "interval":
            try:
                tree = hub.snapshot(workspace, directory / "snapshot.index", seed, protected)
            except NexusError:
                return  # the agent is changing files right now; the next round will succeed
        else:
            tree, absorbed = hub.final_snapshot(workspace, directory / "snapshot.index", seed, protected)
        parent = earlier[0]["commit_sha"] if earlier else run["start_commit"]
        parents = [parent, *([task["merge_parent"]] if task["merge_parent"] else [])]
        if tree == hub.tree_of(parent) and len(parents) == 1:
            return
        seq = earlier[0]["seq"] + 1 if earlier else 1
        commit = hub.commit(tree, parents, f"checkpoint {seq} of {run['id']} ({reason})")
        hub.set_ref(f"refs/nexus/tasks/{task['id']}/{run['id']}", commit)
        fault("checkpoint.committed")
        changes = hub.changes(parent, commit)
        stats: dict[str, Any] = {
            "files": len(changes),
            "added": sum(x.added for x in changes),
            "deleted": sum(x.deleted for x in changes),
            "absorbed_repositories": absorbed,
        }
        progress = self.read_progress(run)
        with self.store.write() as tx:
            if tx.get(db.runs, run["id"])["state"] == "finished":
                return
            tx.insert(
                db.checkpoints, id=new_id("chk"), task_id=task["id"], run_id=run["id"], seq=seq, commit_sha=commit,
                tree_sha=tree, parent_sha=parent, reason=reason, stats=stats, progress=progress, created_at=now(),
            )  # fmt: skip
            tx.update(db.runs, run["id"], end_commit=commit)
            merged = task["merge_parent"]  # from here on, "this task's changes" means: relative to what was merged
            tx.update(
                db.tasks, task["id"], head_commit=commit, merge_parent=None, base_commit=merged or task["base_commit"]
            )
            tx.event("checkpoint.created", **run_refs(run), seq=seq, commit=commit, reason=reason, **stats)

    def read_progress(self, run: Row) -> dict[str, list[str]]:
        text = handoff.read_private(Path(run["workspace"]), "PROGRESS.md")
        return {} if text is None else handoff.parse_progress(clip(text, 60_000))

    # -- how it ended ------------------------------------------------------------------------

    def outcome(self, run: Row, result: dict[str, Any]) -> tuple[str, str]:
        """What happened, from the exit record and the signals in the output."""
        reason, signals = result["reason"], run["signals"]
        detail = result.get("detail") or ""
        # Before every other reason: a run that was also paused or timed out has billed all the same.
        if signals.get("billing") and run["pool_id"] and not self._may_spend(run):
            return "billing_blocked", signals["billing"]
        if reason == "cancelled":  # somebody asked for it, and the outcome says what
            drill = run["stop_intent"] == "simulated_quota"
            return INTENT_OUTCOME.get(run["stop_intent"], "interrupted"), DRILL if drill else ""
        if reason in ("timeout", "idle_timeout", "output_limit"):
            return "timeout", detail
        if reason in ("lost", "supervisor_terminated"):
            return "interrupted", detail
        if reason == "expired":
            return "expired", "the external agent stopped reporting"
        if reason == "setup_failed":
            log = self.directory(run).path / "setup.log"
            said = log.read_text(encoding="utf-8", errors="replace").strip() if log.exists() else ""
            return "setup_failed", clip(said, 2000, tail=True) or detail
        if reason == "checks_tampered":
            return "checks_tampered", detail
        if reason == "spawn_failed":
            return "agent_unavailable", detail
        if limit := signals.get("limit"):
            return "quota_exhausted", limit["message"]
        if signals.get("auth"):
            return "auth_error", signals["auth"]
        final = signals.get("final") or {}
        if result.get("exit_code") == 0 and final.get("ok", False):
            return "completed", ""
        if final.get("submitted"):
            return "handed_back", ""  # what was said about it is the summary of the run
        if signals.get("transient"):
            return "provider_error", signals["transient"]
        how = f"signal {result['signal']}" if result.get("signal") else f"exit code {result.get('exit_code')}"
        return "failed", signals.get("error") or f"ended with {how} and without a result"

    def close(self, tx: Tx, run: Row, outcome: str, error: str) -> bool:
        """Finish the run row exactly once and book what the run says about agent and pool."""
        if tx.get(db.runs, run["id"])["state"] == "finished":
            return False
        self._checked.pop(run["id"], None)
        signals = run["signals"]
        usage = signals.get("usage") or {}
        summary = (signals.get("final") or {}).get("text") or signals.get("last_message")
        tx.update(
            db.runs, run["id"], state="finished", outcome=outcome, error=clip(error, 2000) or None, usage=usage,
            summary=summary, finished_at=now(),
        )  # fmt: skip
        tx.event(
            "run.finished", **run_refs(run), kind=run["kind"], agent_id=run["agent_id"], outcome=outcome, error=error
        )
        if run["agent_id"]:
            self.book(tx, run, outcome, error)
        return True

    def book(self, tx: Tx, run: Row, outcome: str, error: str) -> None:
        """What the end of a run, or of an answer in a conversation, says about its agent and pool."""
        usage, pool = run["signals"].get("usage") or {}, tx.get(db.pools, run["pool_id"])
        if pool["billing"] == "api":
            self._book_cost(tx, run, pool, usage.get("cost_usd"))
        if outcome == "quota_exhausted":
            self._exhaust(tx, run, pool, error)
        elif outcome == "provider_error":
            self._set_exhausted(tx, pool, error, in_seconds(_provider_backoff(tx, pool["id"])), "assumed")
        elif outcome in ("auth_error", "agent_unavailable"):
            detail = f"{outcome}: {clip(error, 500)}"
            tx.update(db.agents, run["agent_id"], health="unavailable", health_detail=detail, probed_at=now())
            tx.event("agent.health", agent_id=run["agent_id"], health="unavailable", detail=clip(error, 500))
        elif outcome == "billing_blocked":
            # Trying again would start spending again, so this stays off until the user has looked at it.
            # The account is what gets billed, so this goes for every agent that draws on it.
            a = db.agents.c
            for other in tx.find(db.agents, a.pool_id == pool["id"], a.enabled):
                tx.update(db.agents, other["id"], enabled=False, health_detail=f"{outcome}: {clip(error, 500)}")
                tx.event("agent.disabled", agent_id=other["id"], why="paid API usage on a subscription pool")
            stop_runs(tx, "billing", db.runs.c.pool_id == pool["id"])
        elif outcome == "completed" and pool["state"] != "available":
            tx.update(db.pools, pool["id"], state="available", reason=None, resets_at=None, reset_source=None)

    def _book_cost(self, tx: Tx, run: Row, pool: Row, cost: float | None) -> None:
        if cost is not None:
            tx.update(db.pools, pool["id"], spent_usd=pool["spent_usd"] + cost)
        elif run["event_seq"] and not run["signals"].get("final"):
            # It worked and was cut off before saying what that cost: possibly everything it was given.
            # Inventing a figure would be a false record, so the rest of the authorisation ends instead.
            left = min(pool["authorized_usd"], pool["spent_usd"])
            tx.update(db.pools, pool["id"], authorized_usd=left)
            tx.event("pool.authorized", pool_id=pool["id"], usd=left, why="a paid run ended without reporting its cost")

    def _exhaust(self, tx: Tx, run: Row, pool: Row, message: str) -> None:
        if run["stop_intent"] == "simulated_quota":
            self._set_exhausted(tx, pool, "simulated by the user", in_seconds(600), "simulated")
            return
        resets_at = _iso_reset((run["signals"].get("limit") or {}).get("resets_at"))
        source = "reported" if resets_at else "assumed"
        self._set_exhausted(tx, pool, message, resets_at or in_seconds(self.config.unknown_reset_backoff), source)

    def _set_exhausted(self, tx: Tx, pool: Row, reason: str, resets_at: str, source: str) -> None:
        tx.update(
            db.pools, pool["id"], state="exhausted", reason=clip(reason, 500), resets_at=resets_at, reset_source=source
        )
        tx.event("pool.exhausted", pool_id=pool["id"], reason=clip(reason, 500), resets_at=resets_at, source=source)


def checks_for(tx: Tx, objective: Row, task: Row | None, purpose: str) -> list[dict[str, Any]]:
    """The commands that a verification for `purpose` has to run."""
    if purpose == "objective":
        return list(objective["checks"])
    assert task
    if purpose == "task":
        return list(task["checks"])
    # Merging: the task's own checks and those of everything that already landed.
    t = db.tasks.c
    landed = tx.find(db.tasks, t.objective_id == objective["id"], t.state == "done", order=t.finished_at)
    combined: dict[str, dict[str, Any]] = {}
    for owner in [task, *landed]:
        for check in owner["checks"]:
            combined.setdefault(check["run"], {**check, "id": f"{owner['key']}:{check['id']}"})
    return list(combined.values())


def window_of(raw: dict[str, Any]) -> dict[str, Any]:
    resets = raw.get("resets_at")
    return {**raw, "resets_at": from_epoch(resets) if isinstance(resets, int | float) else resets}


def _provider_backoff(tx: Tx, pool_id: str) -> int:
    """Escalate wait time (120s -> 300s -> 900s) as provider_error outcomes accumulate on a pool within an hour."""
    cutoff = in_seconds(-PROVIDER_BACKOFF_WINDOW)
    r, m = db.runs.c, db.chat_messages.c
    run_errors = int(
        tx.scalar(
            select(func.count())
            .select_from(db.runs)
            .where(r.pool_id == pool_id, r.outcome == "provider_error", r.finished_at >= cutoff)
        )
        or 0
    )
    chat_errors = int(
        tx.scalar(
            select(func.count())
            .select_from(db.chat_messages)
            .where(m.pool_id == pool_id, m.outcome == "provider_error", m.finished_at >= cutoff)
        )
        or 0
    )
    recent = max(run_errors + chat_errors, 1)
    return PROVIDER_BACKOFF[min(recent - 1, len(PROVIDER_BACKOFF) - 1)]


def _iso_reset(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        try:
            return from_epoch(value)
        except (ValueError, OverflowError, OSError):
            return None
    if isinstance(value, str) and value.strip():
        try:
            moment = parse_iso(value.strip())
        except ValueError:
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        return iso(moment)
    return None


def _small(data: dict[str, Any]) -> dict[str, Any]:
    return data if len(json.dumps(data, default=str)) < 8000 else {"omitted": "too large"}
