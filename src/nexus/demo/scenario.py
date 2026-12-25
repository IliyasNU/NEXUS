"""`nexus demo`: the reference scenario from start to finish, with a restart in the middle.

Everything happens in a directory of its own with its own database and a sample repository. The
user's projects and the normal NEXUS home are not touched.
"""

from __future__ import annotations

import os
import platform
import re
import signal
import subprocess
import sys
import time
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.table import Table

from .. import __version__, config, db, isolation, messages, queries, report
from ..agents.registry import ADAPTERS
from ..db import Row
from ..service import SUBSCRIPTIONS, Nexus
from ..util import Conflict, NexusError
from . import objective

START = "# Todo\n\nУчебный проект: список дел в терминале.\n"


class Scenario:
    def __init__(self, console: Console, root: Path, agents: list[str], settings: dict[str, dict[str, Any]]) -> None:
        self.console = console
        self.root = root
        self.agents = agents
        self.settings = settings
        self.daemon: subprocess.Popen[bytes] | None = None
        self.cursor = 0
        self.simulated = not agents

    def run(self, timeout: float) -> bool:
        if self.root.is_dir() and any(self.root.iterdir()):
            raise NexusError("Choose an empty demo directory")
        repo = self._sample_repository()
        home = self.root / "home"
        home.mkdir(parents=True, exist_ok=True)
        (home / "nexus.toml").write_text("port = 8788\n", encoding="utf-8")  # a NEXUS that runs already keeps its own
        self.nexus = Nexus(config.load(home, database_url="", checkpoint_interval=1 if self.simulated else 5))
        self._add_agents()
        project = self.nexus.add_project(repo, name="todo")
        self.say(f"Каталог демонстрации: {self.root}")
        self._start_daemon()
        try:
            spec = objective()
            if not self.simulated:
                # A complete implementation in one write leaves nothing for the second agent.
                spec.description += (
                    "\nThis is a handoff exercise. Follow the heading at the top of this brief. "
                    "For Start, first implement only add, list and the in-memory repl in one edit. "
                    "Then run the add and list checks and wait 15 seconds for a checkpoint before proceeding. "
                    "For Continue, inspect the existing files and finish all remaining requirements without waiting."
                )
            self.objective = self.nexus.create_objective(project["id"], spec)
            deadline = time.monotonic() + timeout
            self._interrupt_and_restart(deadline)
            state = self._follow(deadline)
            if state == "acceptance":
                with self.nexus.store.read() as tx:
                    first = self._transfer(tx, queries.objective(tx, self.objective["id"]))
                if first is None:
                    self.say("Проверки пройдены, но передача работы не подтверждена. Цель оставлена на приёмке.")
                    self._summary(repo)
                    return False
                self.say("Все проверки пройдены. Принимаем результат вместо вас: в обычной работе это делаете вы.")
                with self.nexus.store.read() as tx:
                    approval = queries.approvals(tx)[0]
                self.nexus.decide(approval["id"], True, "демонстрация")
                state = self._follow(deadline, until=("accepted",))
        finally:
            self._stop_daemon(signal.SIGTERM)
        transferred = self._summary(repo)
        return state == "accepted" and transferred

    # -- preparation -------------------------------------------------------------------------

    def _sample_repository(self) -> Path:
        repo = self.root / "todo-project"
        repo.mkdir(parents=True)
        (repo / "README.md").write_text(START, encoding="utf-8")
        identity = ["-c", "user.name=Demo", "-c", "user.email=demo@localhost", "-c", "commit.gpgsign=false"]
        for command in (["init", "-q", "-b", "main"], ["add", "-A"], [*identity, "commit", "-qm", "Начало"]):
            subprocess.run(["git", *command], cwd=repo, check=True)
        return repo

    def _add_agents(self) -> None:
        if self.simulated:
            first: dict[str, Any] = {"stop": {"after": 2, "how": "quota"}, "delay": 1.0}
            for name, provider, behaviour in (("alpha", "provider-a", first), ("beta", "provider-b", {"delay": 0.4})):
                self.nexus.add_pool(f"{name}-plan", provider, f"Лимит {name}", "none")
                self.nexus.add_agent(name, "mock", f"{name}-plan", config={"behaviour": behaviour})
            self.nexus.update_agent("alpha", priority=1)
            self.agents = ["alpha", "beta"]
            return
        for number, name in enumerate(self.agents):
            if name not in SUBSCRIPTIONS:
                raise NexusError("Unknown adapter {name}. Known: {known}", name=name, known=", ".join(SUBSCRIPTIONS))
            pool_id, label = SUBSCRIPTIONS[name]
            self.nexus.add_pool(pool_id, ADAPTERS[name].provider, label)
            settings = self.settings.get(name, {})
            self.nexus.add_agent(name, name, pool_id, config=settings, priority=len(self.agents) - number)
            probe = self.nexus.probe_agent(name)
            if probe["health"] != "ready":
                raise NexusError("Agent {id} is not ready: {detail}", id=name, detail=queries.problem(probe))

    def _start_daemon(self) -> None:
        with open(self.root / "daemon.log", "ab") as log:
            self.daemon = subprocess.Popen(
                [sys.executable, "-m", "nexus", "engine"], stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                env={**os.environ, "NEXUS_DATABASE_URL":"", "NEXUS_HOME": str(self.nexus.config.home),
                     "NEXUS_CHECKPOINT_INTERVAL": str(self.nexus.config.checkpoint_interval)},
            )  # fmt: skip

    def _stop_daemon(self, how: signal.Signals) -> None:
        if self.daemon:
            self.daemon.send_signal(how)
            self.daemon.wait(40)
            self.daemon = None

    # -- the story ---------------------------------------------------------------------------

    def _interrupt_and_restart(self, deadline: float) -> None:
        """Kill NEXUS while the first agent works, and with real agents, cut that agent off as well."""

        def first_change() -> Row | None:
            with self.nexus.store.read() as tx:
                found = tx.find(db.checkpoints, order=db.checkpoints.c.created_at, limit=1)
                run = tx.get(db.runs, found[0]["run_id"]) if found else None
            return run if run and run["state"] == "running" else None

        while not (run := first_change()):
            if time.monotonic() > deadline or self._state() != "active":
                return
            self._print_events()
            time.sleep(0.1)
        self._print_events()
        self.say("Убиваем процесс NEXUS (SIGKILL) посреди работы агента. Агент об этом не знает и продолжает.")
        self._stop_daemon(signal.SIGKILL)
        time.sleep(0.5)
        # Persist the interruption before the recovered daemon can consume a fast final answer.
        if not self.simulated:
            self.say(f"Обрываем агента {run['agent_id']}, как будто у него кончился лимит.")
            with suppress(Conflict):
                self.nexus.simulate_quota(run["id"])
        self.say("Запускаем NEXUS снова.")
        self._start_daemon()

    def _state(self) -> str:
        """The state of the objective, or "blocked" if a part of it needs the user's help."""
        a = db.approvals.c
        with self.nexus.store.read() as tx:
            stuck = tx.find(db.approvals, a.state == "pending", a.kind != "accept", limit=1)
            return "blocked" if stuck else str(tx.get(db.objectives, self.objective["id"])["state"])

    def _follow(self, deadline: float, until: tuple[str, ...] = ("acceptance", "blocked")) -> str:
        while (state := self._state()) not in until:
            if time.monotonic() > deadline:
                raise NexusError("The demonstration took too long. See {path}", path=self.root)
            self._print_events()
            time.sleep(0.1)
        self._print_events()
        return state

    def _print_events(self) -> None:
        with self.nexus.store.read() as tx:
            rows = queries.events(tx, after=self.cursor, limit=1000, objective_id=self.objective["id"])
        for row in rows:
            self.cursor = row["id"]
            if row["type"] in ("run.created", "run.started", "approval.decided") or row["data"].get("kind") == "verify":
                continue
            style = {"handoff.created": "bold cyan", "run.finished": "yellow", "engine.error": "red"}.get(row["type"])
            when = datetime.fromisoformat(row["ts"].replace("Z", "+00:00")).astimezone()
            self.console.print(f"[dim]{when:%H:%M:%S}[/dim]  ", messages.event(row), style=style, sep="", markup=True)

    def say(self, text: str) -> None:
        self.console.print(f"\n▸ {text}\n", style="bold")

    # -- what came out -----------------------------------------------------------------------

    def _transfer(self, tx: db.Tx, data: Row) -> Row | None:
        """A packet alone does not prove that the requested agents both did work."""
        work = {r["id"]: r for r in data["runs"] if r["kind"] == "work"}
        h = db.handoffs.c
        for packet in tx.find(db.handoffs, h.from_run_id.is_not(None), order=h.created_at):
            before = work.get(packet["from_run_id"])
            after = work.get(packet["to_run_id"])
            if (
                before
                and after
                and before["agent_id"] == self.agents[0]
                and after["agent_id"] == self.agents[1]
                and before["agent_id"] != after["agent_id"]
                and before["outcome"] == "quota_exhausted"
                and after["outcome"] == "completed"
                and before["start_commit"] != before["end_commit"] == packet["commit_sha"]
                and packet["commit_sha"] == after["start_commit"] != after["end_commit"]
            ):
                return queries.brief(tx, packet["id"])
        return None

    def _summary(self, repo: Path) -> bool:
        with self.nexus.store.read() as tx:
            data = queries.objective(tx, self.objective["id"])
            questions = queries.approvals(tx)
            document = report.objective_report(tx, self.objective["id"])
            first = self._transfer(tx, data)
        (self.root / "report.md").write_text(document, encoding="utf-8")
        runs = Table(title="Запуски агентов", title_justify="left")
        for column in ("Агент", "Итог", "Длительность", "Начал с", "Закончил на"):
            runs.add_column(column)
        for run in data["runs"]:
            if run["kind"] == "work":
                cells = (run["agent_id"], messages.label("outcome", run["outcome"]), report.duration(run))
                runs.add_row(*cells, report.short(run["start_commit"]), report.short(run["end_commit"]))
        self.console.print(runs)
        if first:
            status = [
                f"{c['id']}: {messages.label('criterion_status', c['status'])}" for c in first["packet"]["criteria"]
            ]
            self.say(f"Что узнал {first['to_agent']} из пакета, не видя переписки: " + ", ".join(status))
            (self.root / "brief.md").write_text(first["brief"], encoding="utf-8")
        self.console.print(f"Состояние цели: [bold]{messages.label('objective_state', data['state'])}[/bold]")
        for q in questions:
            self.console.print(f"{messages.label('approval', q['kind'])}: {q['task_key'] or 'вся цель'}. {q['why']}")
        (self.root / "evidence.md").write_text(self._evidence(data, first), encoding="utf-8")
        self.console.print(f"Полная история: {self.root / 'report.md'}")
        if first:
            self.console.print(f"Что получил второй агент: {self.root / 'brief.md'}")
        if data["published_branch"]:
            self.console.print(f"Результат: ветка {data['published_branch']} в {repo}")
        if not self.simulated:
            self.console.print(f"Протокол без имён, путей и ключей: {self.root / 'evidence.md'}", soft_wrap=True)
        self.console.print(f"Посмотреть в интерфейсе: NEXUS_HOME={self.nexus.config.home} nexus open", soft_wrap=True)

        return first is not None

    def _evidence(self, data: dict[str, Any], first: dict[str, Any] | None) -> str:
        """What ran, in which versions, and how it ended: for docs/evidence. Without names, paths or keys."""
        with self.nexus.store.read() as tx:
            agents = queries.agents(tx)
        sandboxed = isolation.enabled(self.nexus.config.isolation)
        release = "unknown distribution"
        with suppress(OSError):
            release = platform.freedesktop_os_release()["PRETTY_NAME"]

        def version(text: str | None) -> str:
            # Never copy arbitrary CLI output into a public report.
            found = re.search(r"\b\d+\.\d+\.\d+\b", text or "")
            return found[0] if found else "no version"

        facts = {
            "NEXUS": __version__, "System": f"{release}, Linux {platform.release()}",
            "Sandbox": "on" if sandboxed else "off",
            "Agents": "simulated" if self.simulated else "CLI (model service not independently verified)",
            "Quota cutoff": "simulated",
            "Handoff": "confirmed" if first else "unconfirmed",
            **{a["id"]: f"{ADAPTERS[a['adapter']].title}, {version(a['version'])}" for a in agents},
            "State of the objective": data["state"],
        }  # fmt: skip
        out = [f"# `nexus demo` on {datetime.now():%Y-%m-%d}", "", "| | |", "|---|---|"]
        out += [f"| {name} | {value} |" for name, value in facts.items()]
        out += [
            "",
            "| Run | By | Outcome | Seconds | Checks passed | Tokens in, cached, out |",
            "|---|---|---|---|---|---|",
        ]
        for run in data["runs"]:
            verdict, used = data["verdicts"].get(run["id"]), run["usage"] or {}
            passed = f"{verdict['passed']} of {verdict['total']}" if verdict else ""
            tokens = ", ".join(
                str(n) if type(n := used.get(k)) is int and n >= 0 else "?"
                for k in ("input_tokens", "cached_tokens", "output_tokens")
            )
            spent = report.duration(run).replace(" с", "").replace(" мин", " min")
            cells = (run["kind"], run["agent_id"] or "NEXUS", run["outcome"], spent, passed, tokens if used else "")
            out.append(f"| {' | '.join(map(str, cells))} |")
        if first:
            known = ", ".join(f"{c['id']} {c['status']}" for c in first["packet"]["criteria"])
            out += ["", f"What {first['to_agent']} was told, without the conversation of the agent before it: {known}."]
        return "\n".join(out) + "\n"
