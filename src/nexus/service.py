"""Commands: everything a person or an agent can ask NEXUS to do.

Commands only change the database. Side effects (starting processes, moving refs) belong to the
engine, which picks the changes up. That keeps commands usable from any process: API, CLI, MCP.

`principal` is "human" or "agent:<id>". Operations that need a human check it here, once.
"""

from __future__ import annotations

import contextlib
import hashlib
import math
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlalchemy import Table, delete, select, update

from . import bundle, db
from .agents.base import check_config
from .agents.registry import ADAPTERS, adapter_for
from .config import Config
from .db import Row, Store, Tx
from .engine.states import (
    OBJECTIVE_FINAL,
    TASK_FINAL,
    move_objective,
    move_task,
    refs,
    request_approval,
    withdraw_approvals,
)
from .git import Hub, create_repository, inspect_repository, linux_path, uncommitted
from .messages import label
from .plan import ObjectiveSpec, TaskSpec, validate
from .util import Conflict, NexusError, NotFound, from_epoch, in_seconds, new_id, now, write_atomic

HUMAN = "human"
ROLES = ("work", "review", "plan")
MEMORY_KINDS = ("decision", "constraint", "convention", "risk", "note")
EXTERNAL_LEASE = 1800.0
SUBSCRIPTIONS = {
    "claude-code": ("claude", "Claude"),
    "codex": ("chatgpt", "ChatGPT"),
    "antigravity": ("google-ai", "Google AI"),
}
"""What `register_installed` looks for: adapter to pool. Gemini CLI no longer works with personal plans."""


SETUPS = {
    "package-lock.json": "npm ci",
    "pnpm-lock.yaml": "pnpm install --frozen-lockfile",
    "yarn.lock": "yarn install --frozen-lockfile",
    "bun.lock": "bun install --frozen-lockfile",
    "uv.lock": "uv sync",
    "poetry.lock": "poetry install",
}
"""What a clean copy needs before anything runs in it, by the file that says so."""


class Forbidden(NexusError):
    """The principal may not do this."""


def _project_settings(given: dict[str, Any]) -> dict[str, Any]:
    """`setup`: commands that prepare a fresh workspace. `commands`: what agents may run in a shell."""
    settings = {"setup": [], "commands": [], **given}
    if unknown := set(settings) - {"setup", "commands"}:
        raise NexusError("Unknown project settings: {names}", names=", ".join(sorted(unknown)))
    if not all(isinstance(v, list) and all(isinstance(x, str) and x.strip() for x in v) for v in settings.values()):
        raise NexusError("Project settings must be lists of commands")
    return settings


def require_human(principal: str) -> None:
    if principal != HUMAN:
        raise Forbidden("Only the user can do this")


def is_paused(tx: Tx) -> bool:
    """Whether global pause is active, stored in the existing `meta` table."""
    return tx.scalar(select(db.meta.c.value).where(db.meta.c.key == "system_paused")) == "1"


def present(tx: Tx, table: Table, row_id: str) -> Row:
    """An agent or a pool, unless it was removed: then only the history knows it."""
    row = tx.maybe(table, row_id)
    if not row or row["removed"]:
        raise NotFound("There is no {what} with id {id}", what=table.name.rstrip("s"), id=row_id)
    return row


class Nexus:
    def __init__(self, config: Config, store: Store | None = None) -> None:
        self.config = config
        self.store = store or Store(config.db_url, config)
        _repair_reset_times(self.store)

    def orbit_access(self) -> tuple[str, str]:
        try:
            value = (self.config.home / "orbit.access").read_text()
        except FileNotFoundError:
            return "", ""
        project_id, _, digest = value.partition(":")
        return project_id, digest

    def connect_orbit(self, project_id: str) -> str:
        with self.store.read() as tx:
            tx.get(db.projects, project_id)
        key = secrets.token_urlsafe(32)
        digest = hashlib.sha256(key.encode()).hexdigest()
        write_atomic(self.config.home / "orbit.access", f"{project_id}:{digest}")
        return key

    def disconnect_orbit(self) -> None:
        (self.config.home / "orbit.access").unlink(missing_ok=True)

    def set_paused(self, paused: bool, principal: str = HUMAN) -> bool:
        """Pause or resume all new agent work globally. Active agent runs stop with a checkpoint."""
        require_human(principal)
        with self.store.write() as tx:
            if is_paused(tx) == paused:
                return paused
            value = "1" if paused else "0"
            if tx.scalar(select(db.meta.c.key).where(db.meta.c.key == "system_paused")) is None:
                tx.insert(db.meta, key="system_paused", value=value)
            else:
                tx.connection.execute(update(db.meta).where(db.meta.c.key == "system_paused").values(value=value))
            tx.event("system.paused" if paused else "system.resumed", actor=principal)
            if paused:
                stop_runs(tx, "pause", db.runs.c.kind != "verify")
        return paused

    def backup_database(self, target: Path) -> dict[str, Any]:
        """Create an online SQLite backup via sqlite3.Connection.backup() and verify its integrity."""
        if not self.store.sqlite:
            raise NexusError("Online backup is only supported for SQLite databases")
        source_path = self.store.engine.url.database
        if not source_path or source_path == ":memory:":
            raise NexusError("Online backup is only supported for file-based SQLite databases")
        destination = Path(target).expanduser().resolve()
        if destination.exists() and destination.is_dir():
            raise NexusError("{path} is a directory, name a backup file", path=destination)
        if destination == Path(source_path).resolve():
            raise NexusError("Backup target must be different from the active database")
        destination.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=destination.parent, prefix=f".{destination.name}.")
        os.close(fd)
        tmp = Path(tmp_name)
        try:
            with (
                contextlib.closing(sqlite3.connect(source_path, timeout=30)) as src,
                contextlib.closing(sqlite3.connect(tmp)) as dst,
            ):
                src.backup(dst)
                dst.commit()
                rows = [str(r[0]) for r in dst.execute("PRAGMA integrity_check").fetchall()]
                schema_row = dst.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
            if rows != ["ok"]:
                raise NexusError("Backup integrity check failed: {detail}", detail="; ".join(rows[:5]) or "unknown")
            os.chmod(tmp, 0o600)
            os.replace(tmp, destination)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        return {
            "path": str(destination),
            "size_bytes": destination.stat().st_size,
            "schema_version": int(schema_row[0]) if schema_row else db.SCHEMA_VERSION,
            "integrity_ok": True,
            "created_at": now(),
        }

    def hub(self, project_id: str) -> Hub:
        return Hub(self.config.hubs / f"{project_id}.git")

    def assets(self, objective_id: str) -> Path:
        return self.config.assets / objective_id

    # -- projects --------------------------------------------------------------------------

    def add_project(
        self,
        path: Path | str,
        name: str | None = None,
        branch: str | None = None,
        settings: dict[str, Any] | None = None,
        create: bool = False,
    ) -> Row:
        """With `create`, the project begins with an empty repository in a new directory. Without a word about the
        setup, NEXUS derives it from the lock files."""
        path, given = linux_path(path), _project_settings(settings or {})
        if create:
            wanted = path.expanduser().resolve()
            with self.store.read() as tx:  # before there is anything that would be left behind
                self._refuse_taken(tx, wanted, name or wanted.name)
            create_repository(wanted, branch or "main")
        repo, current = inspect_repository(path)
        project_id = new_id("prj")
        hub = self.hub(project_id)
        hub.create()
        try:
            locked = hub.files(hub.import_source(repo, branch or current), *SETUPS)
            if not given["setup"]:
                given["setup"] = [SETUPS[name] for name in locked]
            with self.store.write() as tx:
                self._refuse_taken(tx, repo, name or repo.name)
                row = tx.insert(
                    db.projects,
                    id=project_id,
                    name=name or repo.name,
                    repo_path=str(repo),
                    default_branch=branch or current,
                    settings=given,
                    created_at=now(),
                )
                tx.event("project.added", actor=HUMAN, project_id=project_id, name=row["name"])
            return row
        except BaseException:
            shutil.rmtree(hub.path, ignore_errors=True)
            raise

    def update_project(
        self,
        project_id: str,
        settings: dict[str, Any] | None = None,
        branch: str | None = None,
        name: str | None = None,
        path: Path | str | None = None,
    ) -> Row:
        """`branch` is where new objectives start. Those that exist already keep their start. `path` is where the
        repository was moved to."""
        with self.store.read() as tx:
            project = tx.get(db.projects, project_id)
        repo = self._moved(project, linux_path(path)) if path else Path(project["repo_path"])
        if branch or path:
            wanted = branch or project["default_branch"]
            self.hub(project_id).import_source(repo, wanted)  # refuses one that is not there
        with self.store.write() as tx:
            project = tx.get(db.projects, project_id)
            given = {"default_branch": branch, "name": (name or "").strip(), "repo_path": path and str(repo)}
            changes: dict[str, Any] = {k: v for k, v in given.items() if v and v != project[k]}
            self._refuse_taken(tx, repo, {**project, **changes}["name"], project_id)
            if settings:
                changes["settings"] = _project_settings({**project["settings"], **settings})
            if changes:
                tx.update(db.projects, project_id, **changes)
                tx.event(
                    "project.updated", actor=HUMAN, project_id=project_id, changes=sorted({*changes, *(settings or {})})
                )
            return tx.get(db.projects, project_id)

    def uncommitted(self, project_id: str) -> int:
        """How many files of the user agents will not see, because they are not in the last commit."""
        with self.store.read() as tx:
            return uncommitted(Path(tx.get(db.projects, project_id)["repo_path"]))

    def _refuse_taken(self, tx: Tx, repo: Path, name: str, own: str = "") -> None:
        if repo.is_relative_to(self.config.home):
            raise NexusError("Repositories inside the NEXUS home cannot be registered")
        p = db.projects.c
        if tx.find(db.projects, p.id != own, (p.repo_path == str(repo)) | (p.name == name)):
            raise Conflict("A project with this repository or name is already registered")

    def _moved(self, project: Row, path: Path) -> Path:
        """The repository at its new place. Another one would get the objectives and the memory of this project."""
        repo, _ = inspect_repository(path)
        if not self.hub(project["id"]).comes_from(repo, project["default_branch"]):
            raise NexusError("{path} is another repository. Add it as a project of its own", path=repo)
        return repo

    def remove_project(self, project_id: str, principal: str = HUMAN) -> None:
        """Forget a project with its objectives, its history and every file NEXUS keeps for it. The repository of
        the user stays as it is, with the branches that were accepted."""
        require_human(principal)
        with self.store.write() as tx:
            project = tx.get(db.projects, project_id)
            o, r, t = db.objectives.c, db.runs.c, db.tasks.c
            if tx.find(db.objectives, o.project_id == project_id, o.state.not_in(OBJECTIVE_FINAL), limit=1):
                raise Conflict("This project still has objectives that are not finished. Cancel them first")
            if tx.find(db.runs, r.project_id == project_id, r.state != "finished", limit=1):
                raise Conflict("Agents of this project are still stopping. Try again in a moment")
            m = db.chat_messages.c
            if tx.find(db.chat_messages, m.project_id == project_id, m.state != "finished", limit=1):
                raise Conflict("The agent is still answering. Wait for it or stop it")
            talks = select(db.chats.c.id).where(db.chats.c.project_id == project_id)
            objectives = select(o.id).where(o.project_id == project_id)
            tasks, runs = (
                select(t.id).where(t.objective_id.in_(objectives)),
                select(r.id).where(r.project_id == project_id),
            )
            files = [self.hub(project_id).path]
            files += [self.config.assets / x["id"] for x in tx.all(objectives)]
            files += [place / x["id"] for x in tx.all(runs) for place in (self.config.runs, self.config.workspaces)]
            files += [self.config.runs / x["id"] for x in tx.find(db.chat_messages, m.project_id == project_id)]
            for table, condition in (
                (db.chat_messages, m.chat_id.in_(talks)),
                (db.chats, db.chats.c.project_id == project_id),
                (db.run_events, db.run_events.c.run_id.in_(runs)),
                (db.handoffs, db.handoffs.c.to_run_id.in_(runs)),
                (db.checkpoints, db.checkpoints.c.run_id.in_(runs)),
                (db.verifications, db.verifications.c.objective_id.in_(objectives)),
                (db.reviews, db.reviews.c.task_id.in_(tasks)),
                (db.memory, db.memory.c.project_id == project_id),
                (db.approvals, db.approvals.c.project_id == project_id),
                (db.events, db.events.c.project_id == project_id),
                (db.runs, r.project_id == project_id),
                (db.task_deps, db.task_deps.c.task_id.in_(tasks)),
                (db.tasks, t.objective_id.in_(objectives)),
                (db.objectives, o.project_id == project_id),
                (db.projects, db.projects.c.id == project_id),
            ):
                tx.connection.execute(delete(table).where(condition))
            tx.event("project.removed", actor=principal, name=project["name"])
        for path in files:
            shutil.rmtree(path, ignore_errors=True)

    # -- agents and pools ------------------------------------------------------------------

    def add_pool(self, pool_id: str, provider: str, label: str, billing: str = "subscription") -> Row:
        if billing not in ("subscription", "api", "none"):
            raise NexusError("billing must be subscription, api or none")
        with self.store.write() as tx:
            row = _put(
                tx, db.pools, "Pool {id} exists already", id=pool_id, provider=provider, label=label, billing=billing,
                authorized_usd=0.0, spent_usd=0.0, state="unknown", reason=None, resets_at=None, reset_source=None,
                windows=[], observed_at=None, removed=False, created_at=now(),
            )  # fmt: skip
            tx.event("pool.added", actor=HUMAN, pool_id=pool_id, billing=billing)
        return row

    def update_pool(self, pool_id: str, label: str) -> Row:
        if not label.strip():
            raise NexusError("A name cannot be empty")
        with self.store.write() as tx:
            present(tx, db.pools, pool_id)
            tx.update(db.pools, pool_id, label=label.strip())
            tx.event("pool.updated", actor=HUMAN, pool_id=pool_id)
            return tx.get(db.pools, pool_id)

    def remove_pool(self, pool_id: str, principal: str = HUMAN) -> None:
        require_human(principal)
        with self.store.write() as tx:
            present(tx, db.pools, pool_id)
            a = db.agents.c
            if users := [x["id"] for x in tx.find(db.agents, a.pool_id == pool_id, a.removed.is_(False), order=a.id)]:
                raise Conflict("Agents still draw on this pool: {names}. Remove them first", names=", ".join(users))
            tx.update(db.pools, pool_id, removed=True, authorized_usd=0.0)
            withdraw_approvals(tx, f"pool:{pool_id}")
            tx.event("pool.removed", actor=principal, pool_id=pool_id)

    def add_agent(
        self,
        agent_id: str,
        adapter: str,
        pool_id: str,
        name: str | None = None,
        capabilities: list[str] | None = None,
        config: dict[str, Any] | None = None,
        max_parallel: int = 1,
        priority: int = 0,
    ) -> Row:
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", agent_id):
            raise NexusError("Agent ids consist of lower case letters, digits, '.', '_' and '-'")
        if agent_id in (HUMAN, "nexus"):  # authors are recorded by agent id
            raise NexusError("The agent id {id} is reserved", id=agent_id)
        check_config(config or {})
        implementation = adapter_for(adapter, config)
        with self.store.write() as tx:
            pool = present(tx, db.pools, pool_id)
            implementation.environment(pool["billing"])  # refuses paid credentials on a subscription
            if pool["billing"] == "api" and not implementation.capabilities.cost:
                raise NexusError(
                    "{adapter} does not report costs, so an authorised amount could not be enforced", adapter=adapter
                )
            row = _put(
                tx, db.agents, "Agent {id} exists already", id=agent_id, name=name or agent_id, adapter=adapter,
                pool_id=pool_id, capabilities=capabilities or list(ROLES), config=config or {}, enabled=True,
                removed=False, max_parallel=max_parallel, priority=priority, health="unknown", health_detail=None,
                version=None, probed_at=None, created_at=now(),
            )  # fmt: skip
            tx.event("agent.added", actor=HUMAN, agent_id=agent_id, adapter=adapter, pool_id=pool_id)
        return row

    def update_agent(self, agent_id: str, **changes: Any) -> Row:
        allowed = {"name", "capabilities", "config", "enabled", "max_parallel", "priority"}
        if unknown := set(changes) - allowed:
            raise NexusError("Cannot change: {names}", names=", ".join(sorted(unknown)))
        with self.store.write() as tx:
            agent = present(tx, db.agents, agent_id)
            if not changes:
                return agent
            if "name" in changes and not changes["name"].strip():
                raise NexusError("A name cannot be empty")
            if "config" in changes:
                check_config(changes["config"])
                pool = tx.get(db.pools, agent["pool_id"])
                adapter_for(agent["adapter"], changes["config"]).environment(pool["billing"])
            tx.update(db.agents, agent_id, **changes)
            tx.event("agent.updated", actor=HUMAN, agent_id=agent_id, changes=sorted(changes))
            return tx.get(db.agents, agent_id)

    def sign_in_agent(self, agent_id: str, own: bool = True) -> Row:
        """Give an agent a sign-in of its own, in this terminal, so that it shares nothing with the sessions the user
        starts. Without `own` it goes back to the sign-in of the user. Nothing changes unless it can work then."""
        with self.store.read() as tx:
            agent = present(tx, db.agents, agent_id)
        config = {k: v for k, v in agent["config"].items() if k != "home"}
        if own:
            if not adapter_for(agent["adapter"]).home_variable:
                raise NexusError("{title} cannot have a sign-in of its own", title=adapter_for(agent["adapter"]).title)
            home = self.config.home / "agents" / agent_id
            home.mkdir(parents=True, exist_ok=True, mode=0o700)
            config["home"] = str(home)
        adapter = adapter_for(agent["adapter"], config)
        if own and adapter.probe().status == "not_signed_in":
            adapter.sign_in()
        probe = adapter.probe()
        if probe.status != "ready":
            raise NexusError("Agent {id} is not ready: {detail}", id=agent_id, detail=label("probe", probe.status))
        self.update_agent(agent_id, config=config)
        return self.probe_agent(agent_id)

    def remove_agent(self, agent_id: str, principal: str = HUMAN) -> None:
        """Take an agent off the lists. What it did stays in the history, and its tasks are free for others."""
        require_human(principal)
        with self.store.write() as tx:
            present(tx, db.agents, agent_id)
            r, t, m = db.runs.c, db.tasks.c, db.chat_messages.c
            if tx.find(db.runs, r.agent_id == agent_id, r.state != "finished", limit=1):
                raise Conflict("Agent {id} is working. Give its task to another agent or pause it first", id=agent_id)
            if tx.find(db.chat_messages, m.agent_id == agent_id, m.state != "finished", limit=1):
                raise Conflict("The agent is still answering. Wait for it or stop it")
            for chat in tx.find(db.chats, db.chats.c.agent_id == agent_id):
                tx.update(db.chats, chat["id"], agent_id=None)
            for task in tx.find(db.tasks, t.pinned_agent == agent_id, t.state.not_in(TASK_FINAL)):
                tx.update(db.tasks, task["id"], pinned_agent=None)
                tx.event("task.reassigned", actor=principal, **refs(tx, task=task), agent_id=None)
            tx.update(db.agents, agent_id, removed=True, enabled=False)
            tx.event("agent.removed", actor=principal, agent_id=agent_id)

    def register_installed(self) -> list[Row]:
        """Add an agent for every supported CLI that is installed and signed in and not known yet."""
        added = []
        with self.store.read() as tx:
            known = {a["adapter"] for a in tx.find(db.agents, db.agents.c.removed.is_(False))}
            pools = {p["id"] for p in tx.find(db.pools, db.pools.c.removed.is_(False))}
        for name, (pool_id, title) in SUBSCRIPTIONS.items():
            probe = None if name in known else adapter_for(name).probe()
            if not probe or probe.status != "ready":
                continue
            if pool_id not in pools:
                self.add_pool(pool_id, ADAPTERS[name].provider, title)
            self.add_agent(name, name, pool_id, name=ADAPTERS[name].title)
            added.append(self.probe_agent(name))
        return added

    def probe_agent(self, agent_id: str) -> Row:
        """Ask the CLI for its version and sign-in state. Costs no quota."""
        with self.store.read() as tx:
            agent = present(tx, db.agents, agent_id)
        adapter = adapter_for(agent["adapter"], agent["config"])
        probe = adapter.probe()
        windows = adapter.read_quota() if probe.status == "ready" else None
        with self.store.write() as tx:
            health = "ready" if probe.status == "ready" else "unavailable"
            tx.update(
                db.agents, agent_id, health=health, health_detail=f"{probe.status}: {probe.detail}".strip(": "),
                version=probe.version, probed_at=now(),
            )  # fmt: skip
            if windows:
                record_quota(tx, agent["pool_id"], windows)
                pool = tx.get(db.pools, agent["pool_id"])
                guessed = pool["state"] == "exhausted" and pool["reset_source"] == "assumed"
                if guessed and all((w.get("used") or 0) < 0.9 for w in windows):
                    _release_pool(tx, pool, "nexus", "the provider reports free quota")
            if health != agent["health"]:
                tx.event("agent.health", agent_id=agent_id, health=health, detail=probe.detail)
            return tx.get(db.agents, agent_id)

    def authorize_spending(self, pool_id: str, usd: float, principal: str = HUMAN) -> None:
        require_human(principal)
        if usd < 0:
            raise NexusError("The amount cannot be negative")
        if not math.isfinite(usd):
            raise NexusError("The amount must be a finite number")
        with self.store.write() as tx:
            pool = present(tx, db.pools, pool_id)
            if pool["billing"] != "api":
                raise NexusError("Only pools with billing 'api' can spend money")
            tx.update(db.pools, pool_id, authorized_usd=usd)
            if usd < pool["authorized_usd"]:
                # A running CLI keeps the limit it was started with. It has to start again under the new one.
                stop_runs(tx, "pause", db.runs.c.pool_id == pool_id)
            tx.event("pool.authorized", actor=principal, pool_id=pool_id, usd=usd)
            withdraw_approvals(tx, f"pool:{pool_id}")

    def mark_pool_available(self, pool_id: str, principal: str = HUMAN) -> None:
        """For the user who knows better, for example after an early reset."""
        require_human(principal)
        with self.store.write() as tx:
            tx.update(db.pools, pool_id, windows=[])
            _release_pool(tx, tx.get(db.pools, pool_id), principal, "set by the user")

    # -- objectives ------------------------------------------------------------------------

    def create_objective(
        self,
        project_id: str,
        spec: ObjectiveSpec | dict[str, Any],
        principal: str = HUMAN,
        *,
        link: Callable[[Tx, str], None] | None = None,
    ) -> Row:
        spec = spec if isinstance(spec, ObjectiveSpec) else validate(spec)
        if principal != HUMAN:
            # Agents may suggest work. The user sees the whole plan before anything happens.
            if spec.tasks is None:
                raise NexusError("A proposal needs a plan with tasks")
            spec = spec.model_copy(update={"autonomy": "supervised", "tasks": as_suggested(spec.tasks)})
        with self.store.read() as tx:
            project = tx.get(db.projects, project_id)
        base = self.hub(project_id).import_source(Path(project["repo_path"]), project["default_branch"])
        objective_id = new_id("obj")
        protected = {}
        for name, content in spec.protected_files.items():
            target = self.assets(objective_id) / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content.encode())
            protected[name] = hashlib.sha256(content.encode()).hexdigest()
        with self.store.write() as tx:
            objective = tx.insert(
                db.objectives, id=objective_id, project_id=project_id, title=spec.title, description=spec.description,
                state="planning", held=False, autonomy=spec.autonomy, checks=[c.model_dump() for c in spec.checks],
                protected=protected, base_commit=base, head_commit=base, created_at=now(), updated_at=now(),
            )  # fmt: skip
            tx.event("objective.created", actor=principal, **refs(tx, objective=objective), title=spec.title)
            if spec.tasks is not None:
                install_plan(tx, objective, spec.tasks, planned_by=principal.removeprefix("agent:"))
            if link:
                link(tx, objective_id)
            return tx.get(db.objectives, objective_id)

    def set_held(self, kind: str, row_id: str, held: bool, principal: str = HUMAN) -> None:
        """Pause or resume a task or a whole objective. Running agents are stopped with a checkpoint."""
        require_human(principal)
        table = {"task": db.tasks, "objective": db.objectives}[kind]
        with self.store.write() as tx:
            row = tx.get(table, row_id)
            if row["state"] in TASK_FINAL + OBJECTIVE_FINAL:
                raise Conflict("This {what} is already {state}", what=kind, state=row["state"])
            if row["held"] == held:
                return
            tx.update(table, row_id, held=held)
            where = refs(tx, task=row) if kind == "task" else refs(tx, objective=row)
            tx.event(f"{kind}.{'paused' if held else 'resumed'}", actor=principal, **where)
            if held:
                column = db.runs.c.task_id if kind == "task" else db.runs.c.objective_id
                stop_runs(tx, "pause", column == row_id, db.runs.c.kind != "verify")

    def cancel_objective(self, objective_id: str, principal: str = HUMAN) -> None:
        require_human(principal)
        with self.store.write() as tx:
            objective = tx.get(db.objectives, objective_id)
            tasks = tx.find(db.tasks, db.tasks.c.objective_id == objective_id)
            for task in tasks:
                if task["state"] not in TASK_FINAL:
                    move_task(tx, task, "cancelled", actor=principal)
            move_objective(tx, objective, "cancelled", actor=principal)
            stop_runs(tx, "cancel", db.runs.c.objective_id == objective_id)
            withdraw_approvals(tx, f"objective:{objective_id}", *(f"task:{t['id']}" for t in tasks))

    # -- tasks -----------------------------------------------------------------------------

    def cancel_task(self, task_id: str, principal: str = HUMAN) -> None:
        """Cancel a task and everything that depends on it."""
        require_human(principal)
        with self.store.write() as tx:
            cancel_with_dependents(tx, tx.get(db.tasks, task_id), principal)

    def retry_task(self, task_id: str, instruction: str = "", principal: str = HUMAN) -> None:
        require_human(principal)
        with self.store.write() as tx:
            task = tx.get(db.tasks, task_id)
            if task["state"] != "blocked":
                raise Conflict(
                    "Task {task} is {state}. Only blocked tasks can be retried", task=task["key"], state=task["state"]
                )
            _unblock(tx, task, instruction, principal)

    def reassign_task(self, task_id: str, agent_id: str | None, principal: str = HUMAN) -> None:
        """Pin a task to an agent, or unpin it. A different agent at work is stopped and handed off."""
        require_human(principal)
        with self.store.write() as tx:
            task = tx.get(db.tasks, task_id)
            if task["state"] in TASK_FINAL:
                raise Conflict("Task {task} is already {state}", task=task["key"], state=task["state"])
            if agent_id and "work" not in present(tx, db.agents, agent_id)["capabilities"]:
                raise Conflict("Agent {id} does not take implementation work", id=agent_id)
            tx.update(db.tasks, task_id, pinned_agent=agent_id)
            tx.event("task.reassigned", actor=principal, **refs(tx, task=task), agent_id=agent_id)
            r = db.runs.c
            if agent_id:
                stop_runs(tx, "reassign", r.task_id == task_id, r.kind == "work", r.agent_id != agent_id)

    def update_draft(self, task_id: str, changes: dict[str, Any], principal: str = HUMAN) -> Row:
        """Edit a planned task before the plan is approved."""
        require_human(principal)
        editable = {"title", "description", "criteria", "checks", "paths", "needs", "priority", "review"}
        if unknown := set(changes) - editable:
            raise NexusError("Cannot change: {names}", names=", ".join(sorted(unknown)))
        with self.store.write() as tx:
            task = tx.get(db.tasks, task_id)
            if task["state"] != "draft":
                raise Conflict("Only tasks of a plan that is still under review can be edited")
            merged = {k: task[k] for k in editable} | changes
            tasks = validate({"title": "x", "tasks": [{"key": task["key"], **merged}]}).tasks
            assert tasks
            values = {k: v for k, v in tasks[0].model_dump().items() if k in changes}
            if changes.get("review") is None:  # what was added may be something that no check can tell
                values["review"] = task["review"] or needs_review(tasks[0].model_copy(update={"review": None}))
            tx.update(db.tasks, task_id, **values)
            tx.event("task.edited", actor=principal, **refs(tx, task=task), changes=sorted(changes))
            return tx.get(db.tasks, task_id)

    def simulate_quota(self, run_id: str, principal: str = HUMAN) -> None:
        """Drill: treat a running agent as if its provider had just refused more work."""
        require_human(principal)
        with self.store.write() as tx:
            run = tx.get(db.runs, run_id)
            if run["state"] != "running" or run["kind"] != "work" or run["stop_intent"] is not None:
                raise Conflict("Only a running work session can be interrupted this way")
            stop_runs(tx, "simulated_quota", db.runs.c.id == run_id)

    # -- approvals -------------------------------------------------------------------------

    def decide(self, approval_id: str, approve: bool, comment: str = "", principal: str = HUMAN) -> None:
        require_human(principal)
        with self.store.write() as tx:
            approval = tx.get(db.approvals, approval_id)
            if approval["state"] != "pending":
                raise Conflict("This request is already {state}", state=approval["state"])
            state = "approved" if approve else "rejected"
            tx.update(db.approvals, approval_id, state=state, comment=comment, decided_by=principal, decided_at=now())
            where = {k: approval[k] for k in ("project_id", "objective_id", "task_id")}
            tx.event(
                "approval.decided",
                actor=principal,
                **where,
                approval_id=approval_id,
                kind=approval["kind"],
                state=state,
            )
            handler = getattr(self, f"_decide_{approval['kind']}")
            handler(tx, approval, approve, comment, principal)

    def _decide_plan(self, tx: Tx, approval: Row, approve: bool, comment: str, principal: str) -> None:
        objective = tx.get(db.objectives, approval["objective_id"])
        if approve:
            activate(tx, objective, principal)
            return
        tasks = tx.find(db.tasks, db.tasks.c.objective_id == objective["id"])
        if comment and approval["detail"]["planned_by"] != HUMAN:  # an agent can write another plan
            fields = ("key", "title", "description", "paths", "criteria", "checks")
            declined = [{k: task[k] for k in fields} for task in tasks]
            tx.update(db.approvals, approval["id"], detail={**approval["detail"], "declined": declined})
            ids = [task["id"] for task in tasks]
            tx.connection.execute(delete(db.task_deps).where(db.task_deps.c.task_id.in_(ids)))
            tx.connection.execute(delete(db.tasks).where(db.tasks.c.id.in_(ids)))
            move_objective(tx, objective, "planning", actor=principal)
            return
        for task in tasks:
            if task["state"] not in TASK_FINAL:
                move_task(tx, task, "cancelled", actor=principal)
        move_objective(tx, objective, "cancelled", actor=principal)

    def _decide_review(self, tx: Tx, approval: Row, approve: bool, comment: str, principal: str) -> None:
        task = tx.get(db.tasks, approval["task_id"])
        verdict = "approve" if approve else "request_changes"
        findings = (
            [] if approve else [{"severity": "major", "file": "", "text": comment or "Rejected without a comment"}]
        )
        tx.insert(
            db.reviews, id=new_id("rev"), task_id=task["id"], reviewer=principal, independence="human",
            commit_sha=task["head_commit"], verdict=verdict, summary=comment, findings=findings, created_at=now(),
        )  # fmt: skip
        if approve:
            move_task(tx, task, "integrating", actor=principal)
        else:
            move_task(tx, task, "ready", actor=principal, feedback={**task["feedback"], "findings": findings})

    def _decide_accept(self, tx: Tx, approval: Row, approve: bool, comment: str, principal: str) -> None:
        if approve:
            return  # the engine publishes the branch and then marks the objective accepted
        objective = tx.get(db.objectives, approval["objective_id"])
        if not comment:
            raise NexusError("Say what should change, so that an agent can act on it")
        add_followup(tx, objective, "change", comment, objective["checks"])
        move_objective(tx, objective, "active", actor=principal)

    def _decide_spend(self, tx: Tx, approval: Row, approve: bool, comment: str, principal: str) -> None:
        pool_id, amount = approval["detail"]["pool_id"], approval["detail"]["usd"]
        if approve:
            pool = tx.get(db.pools, pool_id)
            tx.update(db.pools, pool_id, authorized_usd=pool["spent_usd"] + amount)
            tx.event("pool.authorized", actor=principal, pool_id=pool_id, usd=pool["spent_usd"] + amount)

    def _decide_blocked(self, tx: Tx, approval: Row, approve: bool, comment: str, principal: str) -> None:
        if approval["task_id"]:
            task = tx.get(db.tasks, approval["task_id"])
            if approve:
                _unblock(tx, task, comment, principal)
            else:
                cancel_with_dependents(tx, task, principal)
            return
        objective = tx.get(db.objectives, approval["objective_id"])
        if approve and comment and approval["detail"]["code"] == "final_checks_fail":
            add_followup(tx, objective, "change", comment, objective["checks"])
            move_objective(tx, objective, "active", actor=principal)
        elif approve:
            move_objective(tx, objective, approval["detail"]["resume_as"], actor=principal)
        else:
            move_objective(tx, objective, "cancelled", actor=principal)

    # -- shared memory ---------------------------------------------------------------------

    def remember(
        self, project_id: str, kind: str, text: str, principal: str = HUMAN, objective_id: str | None = None
    ) -> Row:
        with self.store.write() as tx:
            tx.get(db.projects, project_id)
            row = add_memory(tx, project_id, kind, text, principal.removeprefix("agent:"), objective_id=objective_id)
            if row is None:
                raise Conflict("The project memory already contains this")
            return row

    def edit_memory(
        self, memory_id: str, text: str | None = None, status: str | None = None, principal: str = HUMAN
    ) -> None:
        require_human(principal)
        if status not in (None, "active", "retired"):
            raise NexusError("status must be active or retired")
        with self.store.write() as tx:
            entry = tx.get(db.memory, memory_id)
            changes: dict[str, Any] = {"status": status} if status else {}
            if text is not None and text.strip():
                changes.update(text=text.strip(), fingerprint=_fingerprint(text), author=HUMAN)
            tx.update(db.memory, memory_id, **changes)
            tx.event(
                "memory.edited", actor=principal, project_id=entry["project_id"], memory_id=memory_id,
                old=entry["text"], new=changes.get("text", entry["text"]),
                status=changes.get("status", entry["status"]),
            )  # fmt: skip

    # -- external agents (MCP clients and people) -------------------------------------------

    def claim_task(self, agent_id: str, task_id: str) -> Row:
        """Give a ready task to an agent that NEXUS does not start itself."""
        with self.store.write() as tx:
            agent = tx.get(db.agents, agent_id)
            task = tx.get(db.tasks, task_id)
            objective = tx.get(db.objectives, task["objective_id"])
            if adapter_for(agent["adapter"]).capabilities.automated:
                raise Conflict("Agent {id} is started by NEXUS and cannot claim tasks itself", id=agent_id)
            if not agent["enabled"] or "work" not in agent["capabilities"]:
                raise Conflict("Agent {id} does not take implementation work", id=agent_id)
            if task["state"] != "ready" or task["held"] or objective["held"] or objective["state"] != "active":
                raise Conflict(
                    "Task {task} is not available ({state})",
                    task=task["key"], state="paused" if task["held"] or objective["held"] else task["state"],
                )  # fmt: skip
            if task["pinned_agent"] not in (None, agent_id):
                raise Conflict("Task {task} is reserved for {id}", task=task["key"], id=task["pinned_agent"])
            r = db.runs.c
            if len(tx.find(db.runs, r.agent_id == agent_id, r.state != "finished")) >= agent["max_parallel"]:
                raise Conflict("Agent {id} has unfinished work already", id=agent_id)
            return record_work_run(tx, objective, task, agent, [])

    def external_run(self, run_id: str, agent_id: str) -> Row:
        r = db.runs.c
        with self.store.read() as tx:
            run = tx.maybe(db.runs, run_id)
            if not run or run["agent_id"] != agent_id or run["executor"] != "external":
                raise NotFound("Agent {id} has no run {run}", id=agent_id, run=run_id)
            same = (r.task_id == run["task_id"], r.agent_id == agent_id, r.state == "running")
            if run["state"] == "finished" and (newer := tx.find(db.runs, *same, limit=1)):
                raise Conflict("{run} is over. The task goes on as {newer}", run=run_id, newer=newer[0]["id"])
        return run

    def report(self, run_id: str, agent_id: str, text: str) -> None:
        """A sign of life from an external agent. Extends its lease."""
        self.external_run(run_id, agent_id)
        with self.store.write() as tx:
            run = _open_run(tx, run_id)
            seq = run["event_seq"] + 1
            tx.insert(db.run_events, run_id=run_id, seq=seq, ts=now(), kind="message", text=text[:4000], data={})
            tx.update(db.runs, run_id, event_seq=seq, lease_until=in_seconds(EXTERNAL_LEASE))

    def deliver(self, run_id: str, patch: str = "", archive: bytes = b"", principal: str = HUMAN) -> list[str]:
        """Put work that was done elsewhere into the workspace of a run."""
        require_human(principal)
        with self.store.read() as tx:
            run = tx.get(db.runs, run_id)
        if run["executor"] != "external" or run["state"] != "running":
            raise Conflict("Nobody outside of NEXUS works on this task now")
        workspace = Path(run["workspace"])
        if patch.strip():
            return bundle.apply_patch(self.hub(run["project_id"]), workspace, patch)
        return bundle.unpack(workspace, archive)

    def submit(self, run_id: str, agent_id: str, summary: str, complete: bool = True) -> None:
        """Hand the work back. NEXUS checks it like any other result."""
        self.external_run(run_id, agent_id)
        with self.store.write() as tx:
            run = _open_run(tx, run_id)
            final = {"ok": complete, "text": summary, "submitted": True}
            tx.update(db.runs, run_id, signals={**run["signals"], "final": final})
            tx.event("run.submitted", actor=f"agent:{agent_id}", **run_refs(run), complete=complete)


# -- building blocks used by both commands and the engine --------------------------------------------


def _put(tx: Tx, table: Table, refusal: str, **values: Any) -> Row:
    """Insert an agent or a pool, or bring back the one of that name that was removed."""
    known = tx.maybe(table, values["id"])
    if known and not known["removed"]:
        raise Conflict(refusal, id=values["id"])
    if known:
        tx.update(table, values["id"], **values)
        return tx.get(table, values["id"])
    return tx.insert(table, **values)


def _release_pool(tx: Tx, pool: Row, actor: str, why: str) -> None:
    tx.update(db.pools, pool["id"], state="available", reason=None, resets_at=None, reset_source=None)
    tx.event("pool.available", actor=actor, pool_id=pool["id"], why=why)


def _open_run(tx: Tx, run_id: str) -> Row:
    """An external run that still takes reports."""
    run = tx.get(db.runs, run_id)
    if run["state"] != "running" or run["signals"].get("expired"):
        raise Conflict("This run is {state}", state="expired" if run["signals"].get("expired") else run["state"])
    return run


def run_refs(run: Row) -> dict[str, Any]:
    return {"run_id": run["id"], **{k: run[k] for k in ("project_id", "objective_id", "task_id")}}


def stop_runs(tx: Tx, intent: str, *conditions: Any) -> None:
    for run in tx.find(db.runs, db.runs.c.state != "finished", *conditions):
        # Cancelling overrides a softer request that has not taken effect yet.
        if run["stop_intent"] is None or intent == "cancel":
            tx.update(db.runs, run["id"], stop_intent=intent)
            tx.event("run.stopping", **run_refs(run), intent=intent)


def as_suggested(tasks: list[TaskSpec]) -> list[TaskSpec]:
    """A plan written by an agent. Who does the work and whether it gets reviewed is not for the agent to decide."""
    return [task.model_copy(update={"agent": None, "review": task.review or None}) for task in tasks]


def needs_review(spec: TaskSpec) -> bool:
    """Unless the user has decided it, whatever no check can tell is looked at by somebody else."""
    judged = not spec.checks or any(c.check is None for c in spec.criteria)
    return judged if spec.review is None else spec.review


def install_plan(tx: Tx, objective: Row, specs: list[TaskSpec], planned_by: str) -> None:
    """Store the tasks of a plan and either ask for approval or start."""
    ids = {spec.key: new_id("tsk") for spec in specs}
    for spec in specs:
        if spec.agent:
            present(tx, db.agents, spec.agent)
        tx.insert(
            db.tasks, id=ids[spec.key], objective_id=objective["id"], key=spec.key, title=spec.title,
            description=spec.description, state="draft", held=False, needs=spec.needs,
            criteria=[c.model_dump() for c in spec.criteria], checks=[c.model_dump() for c in spec.checks],
            paths=spec.paths, priority=spec.priority, review=needs_review(spec),
            pinned_agent=spec.agent, failures=0, continuations=0, feedback={}, created_at=now(), updated_at=now(),
        )  # fmt: skip
    for spec in specs:
        for dependency in spec.depends_on:
            tx.insert(db.task_deps, task_id=ids[spec.key], depends_on=ids[dependency])
    if objective["autonomy"] == "autonomous" or (planned_by == HUMAN and objective["autonomy"] == "supervised"):
        activate(tx, objective, planned_by)
        return
    move_objective(tx, objective, "plan_review")
    request_approval(
        tx, "plan", f"objective:{objective['id']}", f"Approve the plan for: {objective['title']}",
        {"tasks": len(specs), "planned_by": planned_by}, **refs(tx, objective=objective),
    )  # fmt: skip


def activate(tx: Tx, objective: Row, actor: str) -> None:
    drafts = tx.find(db.tasks, db.tasks.c.objective_id == objective["id"], db.tasks.c.state == "draft")
    if not drafts:
        raise Conflict("No task is left in this plan. Ask for another one or cancel the objective")
    for task in drafts:
        move_task(tx, task, "pending", actor=actor)
    move_objective(tx, objective, "active", actor=actor)


def add_followup(tx: Tx, objective: Row, prefix: str, text: str, checks: list[dict[str, Any]]) -> None:
    """A task that repairs an objective whose parts are done but whose whole is not right.

    Its words are in the user's language, like those of the tasks the user or a planner has written.
    """
    keys = {t["key"] for t in tx.find(db.tasks, db.tasks.c.objective_id == objective["id"])}
    key = next(k for n in range(1, 1000) if (k := f"{prefix}-{n}") not in keys)
    criteria = [{"id": c["id"], "text": label("followup", "criterion"), "check": c["id"]} for c in checks]
    judged = prefix == "change" or not checks
    if judged:  # the checks passed before the user asked for a change, so they cannot tell whether it was made
        criteria.insert(0, {"id": key, "text": text, "check": None})
    task = tx.insert(
        db.tasks, id=new_id("tsk"), objective_id=objective["id"], key=key,
        title=label("followup", prefix), description=text, criteria=criteria, review=judged,
        state="pending", held=False, needs=[], checks=checks, paths=[], priority=0,
        failures=0, continuations=0, feedback={}, created_at=now(), updated_at=now(),
    )  # fmt: skip
    tx.event("task.added", **refs(tx, task=task), key=task["key"])


def cancel_with_dependents(tx: Tx, task: Row, principal: str) -> None:
    if task["state"] in TASK_FINAL:
        raise Conflict("Task {task} is already {state}", task=task["key"], state=task["state"])
    queue = [task]
    while queue:
        current = queue.pop()
        if tx.get(db.tasks, current["id"])["state"] in TASK_FINAL:
            continue
        move_task(tx, current, "cancelled", actor=principal)
        stop_runs(tx, "cancel", db.runs.c.task_id == current["id"])
        withdraw_approvals(tx, f"task:{current['id']}")
        d = db.task_deps.c
        dependents = select(d.task_id).where(d.depends_on == current["id"])
        queue += tx.find(db.tasks, db.tasks.c.id.in_(dependents))


def _unblock(tx: Tx, task: Row, instruction: str, principal: str) -> None:
    feedback = {**task["feedback"], **({"human": instruction} if instruction else {})}
    move_task(tx, task, "ready", actor=principal, failures=0, continuations=0, feedback=feedback)
    withdraw_approvals(tx, f"task:{task['id']}")


def record_work_run(tx: Tx, objective: Row, task: Row, agent: Row, candidates: list[dict[str, Any]]) -> Row:
    """Create the run and move the task, in one transaction. Nothing is started yet."""
    base = task["base_commit"] or objective["head_commit"]
    start = task["head_commit"] or base
    r = db.runs.c
    previous = tx.find(db.runs, r.task_id == task["id"], r.kind == "work")
    external = not adapter_for(agent["adapter"]).capabilities.automated
    run = tx.insert(
        db.runs, id=new_id("run"), project_id=objective["project_id"], objective_id=objective["id"], task_id=task["id"],
        kind="work", purpose="", seq=len(previous) + 1, agent_id=agent["id"], pool_id=agent["pool_id"],
        executor="external" if external else "supervised", state="created", start_commit=start, end_commit=start,
        signals={}, usage={}, out_offset=0, err_offset=0, event_seq=0, created_at=now(),
    )  # fmt: skip
    move_task(
        tx, task, "running", base_commit=base, head_commit=start, continuations=task["continuations"] + bool(previous)
    )
    tx.event("run.created", **run_refs(run), kind="work", agent_id=agent["id"], candidates=candidates)
    return run


def _fingerprint(text: str) -> str:
    return hashlib.sha256(re.sub(r"\W+", " ", text.lower()).strip().encode()).hexdigest()


def add_memory(tx: Tx, project_id: str, kind: str, text: str, author: str, **references: Any) -> Row | None:
    """Store a memory entry, unless the same statement is there already (also if it was retired)."""
    if kind not in MEMORY_KINDS:
        raise NexusError("kind must be one of {names}", names=", ".join(MEMORY_KINDS))
    if not text.strip():
        raise NexusError("An empty note cannot be stored")
    fingerprint = _fingerprint(text)
    m = db.memory.c
    if tx.find(db.memory, m.project_id == project_id, m.fingerprint == fingerprint):
        return None
    row = tx.insert(
        db.memory, id=new_id("mem"), project_id=project_id, kind=kind, text=text.strip(), author=author,
        status="active",
        fingerprint=fingerprint, created_at=now(), updated_at=now(), **references,
    )  # fmt: skip
    where = {k: v for k, v in references.items() if v}
    tx.event("memory.added", actor=author, project_id=project_id, **where, kind=kind, text=text.strip()[:300])
    return row


def _reset_time(value: Any) -> str | None:
    # Earlier Codex reports stored Unix seconds in JSON and decimal text in a String column.
    if value is None or (isinstance(value, str) and not re.fullmatch(r"-?[0-9]+(?:[.][0-9]+)?", value)):
        return value
    try:
        return from_epoch(float(value))
    except (ValueError, OverflowError, OSError, TypeError):
        return None


def _windows(windows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{**w, "resets_at": _reset_time(w["resets_at"])} if "resets_at" in w else w for w in windows]


def _repair_reset_times(store: Store) -> None:
    """Repair old pools before either scheduling or displaying them, without refreshing observations."""
    with store.read() as tx:
        ids = [
            p["id"]
            for p in tx.find(db.pools)
            if _reset_time(p["resets_at"]) != p["resets_at"] or _windows(p["windows"]) != p["windows"]
        ]
    if ids:
        with store.write() as tx:
            for pool_id in ids:
                pool = tx.get(db.pools, pool_id)
                tx.update(
                    db.pools, pool_id, resets_at=_reset_time(pool["resets_at"]), windows=_windows(pool["windows"])
                )


def record_quota(tx: Tx, pool_id: str, windows: list[dict[str, Any]]) -> None:
    """Store what a provider reported. Windows the report does not mention stay as they were."""
    pool = tx.get(db.pools, pool_id)
    windows = _windows(windows)
    merged = {w["name"]: w for w in pool["windows"]} | {w["name"]: w for w in windows}
    changes: dict[str, Any] = {"windows": list(merged.values()), "observed_at": now()}
    full = [w["resets_at"] for w in windows if (w.get("used") or 0) >= 0.99 and w.get("resets_at")]
    if pool["state"] == "unknown":
        changes["state"] = "available"
    elif pool["state"] == "exhausted" and pool["reset_source"] == "assumed" and full:
        changes.update(resets_at=max(full), reset_source="reported")  # better than our guess
    tx.update(db.pools, pool_id, **changes)
