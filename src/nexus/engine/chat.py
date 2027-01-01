"""Life of an answer in a conversation: start the agent, follow it, and record what it said (ADR 0010).

Like a run (runs.py), it is a process with a supervisor of its own, and every step can be repeated. Unlike a run it
belongs to no task, saves no files, and does not wait for a free place: somebody is sitting in front of it.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from .. import chats, db, isolation
from ..agents.base import Adapter, Job, fold
from ..agents.registry import adapter_for
from ..db import Row, Tx
from ..faults import fault
from ..runner.rundir import RunDir, Spec
from ..service import record_quota
from ..util import NexusError, age_seconds, clip, now
from . import handoff
from .runs import LIMIT_GRACE, CannotLaunch, Runs, window_of
from .selection import for_chat

SWITCH = ("quota_exhausted", "auth_error", "agent_unavailable", "provider_error", "billing_blocked")
"""Ends that say nothing about the question. Another agent can answer it."""
STEPS = 100


def _chat_adapter(agent: Row) -> Adapter:
    config = {k: v for k, v in agent["config"].items() if k not in ("env", "env_passthrough")}
    return adapter_for(agent["adapter"], config)


class Answers:
    def __init__(self, runs: Runs) -> None:
        self.runs = runs
        self.nexus = runs.nexus
        self.store = runs.store
        self.config = runs.config

    def open(self, tx: Tx) -> list[Row]:
        m = db.chat_messages.c
        return tx.find(db.chat_messages, m.state != "finished", order=m.created_at)

    def advance(self, answer: Row) -> None:
        if answer["state"] == "created":
            self._launch(answer)
        else:
            self._observe(answer)

    def _launch(self, answer: Row) -> None:
        """Safe to repeat after a crash at any point, as in runs.py."""
        directory = self.runs.directory(answer)
        if not (directory.path / "spec.json").exists():
            if answer["stop_intent"]:
                self._finish(answer, "cancelled", "")
                return
            try:
                spec, stdin = self._prepare(answer, directory)
            except CannotLaunch as error:
                self._finish(answer, "agent_unavailable", str(error))
                return
            except (NexusError, OSError) as error:  # such as a repository that was moved: the user has to know
                self._finish(answer, "failed", str(error))
                return
            directory.prepare(spec, stdin)
        fault("launch.workspace_ready")
        if answer["stop_intent"]:
            directory.request_stop(answer["stop_intent"])
        directory.launch()
        fault("launch.spawned")
        if not directory.wait_claimed():
            raise NexusError("the supervisor process did not start")
        with self.store.write() as tx:
            if tx.get(db.chat_messages, answer["id"])["state"] == "created":
                tx.update(db.chat_messages, answer["id"], state="running", started_at=now())

    def _prepare(self, answer: Row, directory: RunDir) -> tuple[Spec, str | None]:
        with self.store.read() as tx:
            chat = tx.get(db.chats, answer["chat_id"])
            project = tx.get(db.projects, chat["project_id"])
            agent = tx.get(db.agents, answer["agent_id"])
            pool = tx.get(db.pools, answer["pool_id"])
        hub = self.nexus.hub(project["id"])
        commit = hub.import_source(Path(project["repo_path"]), project["default_branch"])
        workspace = self.config.workspaces / answer["id"]
        hub.create_workspace(commit, workspace)
        with self.store.read() as tx:
            brief = chats.brief(tx, chat, project, commit)
            said, _ = chats.conversation(tx, chat["id"])
        handoff.write_private_files(workspace, {"kind": "chat", "messages": said}, brief)
        adapter = _chat_adapter(agent)
        isolated = isolation.enabled(self.config.isolation)
        job = Job("chat", workspace, directory.path, brief, billing=pool["billing"], isolated=isolated)
        try:
            launch = adapter.launch(job)
        except NexusError as error:
            raise CannotLaunch(str(error)) from error
        spec = Spec(
            run_id=answer["id"],
            argv=[*self.runs.sandbox(workspace, adapter), *launch.argv],
            cwd=str(workspace),
            env=launch.env,
            timeout=self.config.run_timeout,
            idle_timeout=self.config.idle_timeout,
            grace=self.config.stop_grace,
            stop_signal=launch.stop_signal,
        )
        return spec, launch.stdin

    def _observe(self, answer: Row) -> None:
        directory = self.runs.directory(answer)
        # In this order for the same reason as in runs.py: what was written before the end is then complete.
        alive, result = directory.alive(), directory.result()
        answer = self._ingest(answer, directory, final=result is not None or not alive)
        if result is None and not alive:
            result = directory.result()
            if result is None:
                directory.kill_leftovers(answer["id"])
                result = {"reason": "lost", "detail": "the supervisor process disappeared"}
        if result is not None:
            self._finish(answer, *self.runs.outcome(answer, result))
            return
        signals, intent = answer["signals"], answer["stop_intent"]
        if signals.get("billing"):
            intent = "billing"
        elif not intent and (limit := signals.get("limit")) and age_seconds(limit["at"]) > LIMIT_GRACE:
            intent = "quota"
        if intent:
            if intent != answer["stop_intent"]:
                with self.store.write() as tx:
                    tx.update(db.chat_messages, answer["id"], stop_intent=intent)
            directory.request_stop(intent)

    def _ingest(self, answer: Row, directory: RunDir, final: bool) -> Row:
        """Offset and content commit together, so that nothing is read twice."""
        with self.store.read() as tx:
            agent = tx.get(db.agents, answer["agent_id"])
        adapter = _chat_adapter(agent)
        for stream, column in (("stdout", "out_offset"), ("stderr", "err_offset")):
            while True:
                lines, offset = directory.read_lines(stream, answer[column], final)
                if offset == answer[column]:
                    break
                signals, steps, seq, at = dict(answer["signals"]), list(answer["steps"]), answer["event_seq"], now()
                with self.store.write() as tx:
                    for event in (event for line in lines for event in adapter.parse(stream, line)):
                        if event.kind == "message" and not signals.get("streaming") and signals.get("last_message"):
                            # Only the last message is the answer. The ones before it tell what the agent is doing.
                            steps.append({"kind": "message", "text": clip(signals["last_message"], 1000)})
                        elif event.kind == "tool":
                            steps.append({"kind": "tool", "text": clip(event.text, 300)})
                        fold(signals, event, at)
                        if event.kind == "quota":
                            windows = [window_of(w) for w in event.data.get("windows", [])]
                            record_quota(tx, answer["pool_id"], windows)
                        seq += 1
                    values = {
                        column: offset, "event_seq": seq, "signals": signals, "steps": steps[-STEPS:],
                        "text": chats.visible(signals.get("last_message", "")),
                    }  # fmt: skip
                    tx.update(db.chat_messages, answer["id"], **values)
                answer = {**answer, **values}
                fault("ingest.committed")
        return answer

    def _finish(self, answer: Row, outcome: str, error: str) -> None:
        with self.store.write() as tx:
            answer = {**answer, **tx.get(db.chat_messages, answer["id"])}
            if answer["state"] == "finished":
                return
            signals = answer["signals"]
            said = (signals.get("final") or {}).get("text") or signals.get("last_message") or ""
            tx.update(
                db.chat_messages, answer["id"], state="finished", outcome=outcome, error=clip(error, 2000) or None,
                text=chats.visible(said), proposal=chats.proposal(said) if outcome == "completed" else None,
                usage=signals.get("usage") or {}, finished_at=now(),
            )  # fmt: skip
            self.runs.book(tx, answer, outcome, error)
            chat = tx.get(db.chats, answer["chat_id"])
            tx.update(db.chats, chat["id"], updated_at=now())
            tx.event(
                "chat.answered", project_id=chat["project_id"], chat_id=chat["id"], agent_id=answer["agent_id"],
                outcome=outcome,
            )  # fmt: skip
            if other := self._next(tx, chat, answer, outcome):
                chats.add_answer(tx, chat, other, "nexus")
        fault("finish.recorded")
        shutil.rmtree(self.config.workspaces / answer["id"], ignore_errors=True)

    def _next(self, tx: Tx, chat: Row, answer: Row, outcome: str) -> Row | None:
        """Who tries the same question now: another agent, or the same once more after a restart of the computer."""
        if answer["stop_intent"] == "cancel":
            return None
        m = db.chat_messages.c
        asked = tx.find(db.chat_messages, m.chat_id == chat["id"], m.role == "user", order=m.seq.desc(), limit=1)
        tried = tx.find(db.chat_messages, m.chat_id == chat["id"], m.role == "agent", m.seq > asked[0]["seq"])
        if outcome == "interrupted" and sum(x["outcome"] == "interrupted" for x in tried) < 2:
            failed = {x["agent_id"] for x in tried if x["outcome"] in SWITCH}
            return for_chat(tx, self.config, answer["agent_id"], failed)
        if outcome in SWITCH:
            return for_chat(tx, self.config, None, {x["agent_id"] for x in tried})
        return None
