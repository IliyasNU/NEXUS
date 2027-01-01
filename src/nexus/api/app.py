"""The API. Handlers translate HTTP into commands (service.py) and read models (queries.py)."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import threading
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, FastAPI, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from starlette.requests import HTTPConnection
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .. import __version__, background, bundle, db, isolation, messages, queries
from .. import chats as talks
from ..engine.engine import PROCESSES, daemon_running
from ..plan import parse_yaml
from ..report import objective_report
from ..service import Forbidden, Nexus, is_paused
from ..util import Conflict, NexusError, NotFound, in_seconds
from . import orbit
from .security import Gate, given_token

STREAM_INTERVAL = 0.4
HEARTBEAT = 15.0
UPLOAD_LIMIT = 40 * 1024 * 1024
BIG = 2**63  # the first number that fits no column
DEPTH = 50  # of lists in lists
Position = Annotated[int, Query(ge=0, lt=BIG)]
# Everything the dashboard needs comes from NEXUS itself. Next.js puts its start data into inline scripts.
CONTENT_POLICY = (
    "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
    "frame-ancestors 'none'"
)


Changed = Literal["objective", "task", "run", "checkpoint"]
Parallel = Annotated[int, Field(ge=1, le=32)]
Priority = Annotated[int, Field(ge=-1000, le=1000)]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NewProject(Body):
    path: str
    name: str | None = None
    branch: str | None = None
    settings: dict[str, Any] = {}
    create: bool = False


class ProjectChange(Body):
    name: str | None = None
    path: str | None = None
    branch: str | None = None
    settings: dict[str, Any] | None = None


class AcceptProposal(Body):
    title: str | None = None
    description: str | None = None
    autonomy: Literal["manual", "supervised", "autonomous"] | None = None


class NewObjective(Body):
    spec: dict[str, Any] | None = None
    plan_yaml: str | None = None


class NewPool(Body):
    id: str
    provider: str
    label: str
    billing: str = "subscription"


class PoolChange(Body):
    label: str


class NewAgent(Body):
    id: str
    adapter: str
    pool_id: str
    name: str | None = None
    capabilities: list[str] | None = None
    config: dict[str, Any] = {}
    max_parallel: Parallel = 1
    priority: Priority = 0


class AgentChange(Body):
    name: str | None = None
    capabilities: list[str] | None = None
    config: dict[str, Any] | None = None
    enabled: bool | None = None
    max_parallel: Parallel | None = None
    priority: Priority | None = None


class Amount(Body):
    usd: float


class Assignment(Body):
    agent_id: str | None


class Instruction(Body):
    instruction: str = ""


class Decision(Body):
    approve: bool
    comment: str = ""


class Note(Body):
    kind: str = "note"
    text: str


class NoteChange(Body):
    text: str | None = None
    status: str | None = None


class NewChat(Body):
    project_id: str
    text: str
    agent_id: str | None = None


class ChatChange(Body):
    title: str | None = None
    agent_id: str | None = None


class Said(Body):
    text: str


class Submission(Body):
    summary: str
    complete: bool = True
    patch: str = ""
    archive_base64: str = ""


def create_app(
    nexus: Nexus, hosts: set[str] | None = None, static: Path | None = None, stopping: threading.Event | None = None
) -> FastAPI:
    """`stopping` ends the event streams, which would otherwise keep the server from closing."""
    gate = Gate(nexus.config.token(), hosts or set())
    app = FastAPI(title="NEXUS", version=__version__, docs_url=None, redoc_url=None, openapi_url="/api/openapi.json")

    app.add_middleware(Guard, gate=gate)

    @app.exception_handler(NexusError)
    async def refused(_: Request, error: NexusError) -> JSONResponse:
        status = {NotFound: 404, Conflict: 409, Forbidden: 403}.get(type(error), 400)
        return _problem(status, str(error), messages.error(error))

    @app.exception_handler(RequestValidationError)
    async def malformed(_: Request, error: RequestValidationError) -> JSONResponse:
        first = error.errors()[0]
        where = ".".join(map(str, first["loc"]))
        words = messages.issue(where, first["type"], first["msg"], first.get("ctx") or {})
        return _problem(422, f"{where}: {first['msg']}", words)

    @app.exception_handler(Exception)
    async def broken(_: Request, error: Exception) -> JSONResponse:
        """The traceback is in the log of the daemon."""
        words = f"Внутренняя ошибка NEXUS. Подробности в {nexus.config.home / 'serve.log'}"
        if isinstance(error, OSError | SQLAlchemyError):
            words = messages.system_error(error)
        return _problem(500, type(error).__name__, words)

    app.include_router(_reading(nexus, stopping or threading.Event()))
    app.include_router(_commands(nexus))
    app.include_router(orbit.router(nexus))
    if static and static.is_dir():
        app.mount("/", StaticFiles(directory=static, html=True))
    else:

        @app.get("/")
        def no_dashboard() -> PlainTextResponse:
            return PlainTextResponse("Интерфейс не собран. Запустите в каталоге NEXUS: scripts/setup.sh\n", 503)

    return app


class Guard:
    """Refuses strangers and adds the security headers.

    Plain ASGI: FastAPI's own middleware decorator would sit between the event stream and its client.
    """

    def __init__(self, app: ASGIApp, gate: Gate) -> None:
        self.app = app
        self.gate = gate

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            if scope["type"] == "lifespan":
                await self.app(scope, receive, send)
            return  # there are no web sockets
        connection = HTTPConnection(scope)
        path = scope["path"]
        private = path.startswith("/api/")

        async def with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("Referrer-Policy", "no-referrer")
                headers.setdefault("X-Frame-Options", "DENY")
                headers.setdefault("Content-Security-Policy", CONTENT_POLICY)
                # The names of Next.js files change with their contents, those of the pages do not.
                lasting = "public, max-age=31536000, immutable" if path.startswith("/_next/static/") else "no-cache"
                headers.setdefault("Cache-Control", "no-store" if private else lasting)
            await send(message)

        app = self.app
        if refused := self.gate.refusal(connection):
            app = _problem(*refused)
        elif private and not self.gate.knows(connection):
            known = "Неверный ключ доступа" if given_token(connection) else "Сначала войдите: ссылку покажет nexus link"
            app = _problem(401, "sign in first", known)
        await app(scope, receive, with_headers)


def _problem(status: int, detail: str, message: str | None = None) -> JSONResponse:
    return JSONResponse({"error": {"message": message or detail, "detail": detail}}, status)


async def usable(request: Request) -> None:
    """Refuse what fits neither a column nor a path: NUL bytes, half characters, numbers beyond 64 bits.
    Lists in lists without end could be stored, but after that no answer that contains them can be sent."""

    def fits(value: Any, depth: int = 0) -> bool:
        if isinstance(value, dict):
            value = [*value, *value.values()]
        if isinstance(value, list):
            return depth < DEPTH and all(fits(v, depth + 1) for v in value)
        return value == db.storable(value) if isinstance(value, str) else not isinstance(value, int) or abs(value) < BIG

    given: list[Any] = [*request.path_params.values(), *request.query_params.values()]
    if request.method != "GET":
        with contextlib.suppress(ValueError, RecursionError):  # no body, or none that a command could read
            given.append(await request.json())
    if not fits(given):
        raise NexusError("The request contains text or numbers that cannot be stored")


# -- reading -----------------------------------------------------------------------------------------


def _reading(nexus: Nexus, stopping: threading.Event) -> APIRouter:
    api = APIRouter(prefix="/api", dependencies=[Depends(usable)])
    store = nexus.store

    @api.get("/state")
    def state() -> dict[str, Any]:
        since, e = in_seconds(-86400), db.events.c
        with store.read() as tx:
            found = queries.overview(tx, soft_limit=nexus.config.quota_soft_limit)
            paused = is_paused(tx)
            errors_count = int(
                tx.scalar(select(func.count()).select_from(db.events).where(e.type == "engine.error", e.ts > since))
                or 0
            )
        works, why = isolation.works()
        found["system"] = {
            "version": __version__,
            "running": daemon_running(nexus.config.home),
            "paused": paused,
            "errors_count": errors_count,
            "isolation": {"mode": nexus.config.isolation, "works": works, "detail": messages.detail(why)},
            "max_parallel_runs": nexus.config.max_parallel_runs,
            "quota_soft_limit": nexus.config.quota_soft_limit,
            "keep_logs_days": nexus.config.keep_logs_days,
            "disk_free": background.free_space(nexus.config),
        }
        return found

    @api.get("/diagnostics")
    def diagnostics() -> dict[str, Any]:
        with store.read() as tx:
            return queries.diagnostics(tx, nexus.config)

    @api.get("/objectives")
    def objectives(project_id: str | None = None) -> list[dict[str, Any]]:
        """All of them, also those that finished long ago and are no longer in `/state`."""
        with store.read() as tx:
            return queries.objectives(tx, *([db.objectives.c.project_id == project_id] if project_id else []))

    @api.get("/projects/{project_id}/uncommitted")
    def uncommitted(project_id: str) -> dict[str, int]:
        return {"files": nexus.uncommitted(project_id)}

    @api.get("/objectives/{objective_id}")
    def objective(objective_id: str) -> dict[str, Any]:
        with store.read() as tx:
            return queries.objective(tx, objective_id)

    @api.get("/objectives/{objective_id}/report")
    def report(objective_id: str) -> Response:
        """The whole story of an objective as a Markdown file."""
        with store.read() as tx:
            text = objective_report(tx, objective_id)
        headers = {"Content-Disposition": f'attachment; filename="{objective_id}.md"'}
        return Response(text, media_type="text/markdown; charset=utf-8", headers=headers)

    @api.get("/tasks/{task_id}")
    def task(task_id: str) -> dict[str, Any]:
        with store.read() as tx:
            return queries.task(tx, task_id)

    @api.get("/runs/{run_id}")
    def run(run_id: str) -> dict[str, Any]:
        with store.read() as tx:
            return queries.run(tx, run_id)

    @api.get("/runs/{run_id}/events")
    def run_events(run_id: str, after: Position = 0, limit: int = Query(500, ge=1, le=2000)) -> list[dict[str, Any]]:
        with store.read() as tx:
            return queries.run_events(tx, run_id, after, limit)

    @api.get("/runs/{run_id}/log")
    def run_log(
        run_id: str,
        stream: Literal["stdout", "stderr", "setup"] = "stdout",
        tail: int = Query(100_000, ge=1, le=5_000_000),
        whole: bool = False,
    ) -> Response:
        """The end of what the program has printed, or all of it. `X-Full-Size` tells how much there is altogether."""
        with store.read() as tx:
            tx.get(db.runs, run_id)
        path = nexus.config.runs / run_id / f"{stream}.log"
        if not path.exists():
            return PlainTextResponse("", headers={"X-Full-Size": "0"})
        size = path.stat().st_size
        start = 0 if whole else max(0, size - tail)

        def content() -> Iterator[bytes]:
            """Exactly as much as was announced: the program may still be printing."""
            with open(path, "rb") as handle:
                handle.seek(start)
                while (left := size - handle.tell()) and (part := handle.read(min(left, 1 << 20))):
                    yield part

        headers = {"X-Full-Size": str(size), "Content-Length": str(size - start)}
        return StreamingResponse(content(), media_type="text/plain; charset=utf-8", headers=headers)

    @api.get("/runs/{run_id}/bundle")
    def run_bundle(run_id: str) -> Response:
        """The brief and the files of a task that somebody outside of NEXUS works on."""
        with store.read() as tx:
            row = tx.get(db.runs, run_id)
        if row["executor"] == "external" and row["state"] == "created":
            raise Conflict("The task is still being prepared. Try again in a moment")
        if row["executor"] != "external" or row["state"] != "running":
            raise Conflict("Nobody outside of NEXUS works on this task now")
        headers = {"Content-Disposition": f'attachment; filename="nexus-{run_id}.zip"'}
        return Response(bundle.export(Path(row["workspace"])), media_type="application/zip", headers=headers)

    @api.get("/handoffs/{handoff_id}")
    def handoff(handoff_id: str) -> dict[str, Any]:
        with store.read() as tx:
            return queries.brief(tx, handoff_id)

    @api.get("/diff/{kind}/{row_id}")
    def diff(kind: Changed, row_id: str, path: str | None = None) -> Any:
        """What an objective, a task, a run or a single checkpoint changed."""
        with store.read() as tx:
            project_id, old, new = queries.change_range(tx, kind, row_id)
        return queries.changes(nexus.hub(project_id), old, new, path)

    @api.get("/file/{kind}/{row_id}")
    def file(kind: Changed, row_id: str, path: str, before: bool = False) -> Response:
        """One file after the change, or before it. It comes from an agent, so a browser may save but not open it."""
        with store.read() as tx:
            project_id, old, new = queries.change_range(tx, kind, row_id)
        found = nexus.hub(project_id).open_file(old if before else new, path)
        if not found:
            raise NotFound("{path} is not part of this version", path=path)
        headers = {"Content-Length": str(found[0]), "Content-Disposition": "attachment"}
        return StreamingResponse(found[1], media_type="application/octet-stream", headers=headers)

    @api.get("/archive/{kind}/{row_id}")
    def archive(kind: Changed, row_id: str) -> Response:
        """The whole project as it is after the change, to look at it or to try it out before it is accepted."""
        with store.read() as tx:
            project_id, _, new = queries.change_range(tx, kind, row_id)
        headers = {"Content-Disposition": f'attachment; filename="nexus-{row_id}.zip"'}
        return StreamingResponse(nexus.hub(project_id).archive(new), media_type="application/zip", headers=headers)

    @api.get("/projects/{project_id}/memory")
    def memory(project_id: str) -> list[dict[str, Any]]:
        with store.read() as tx:
            return queries.project_memory(tx, project_id)

    @api.get("/approvals")
    def approvals(state: Literal["pending", "approved", "rejected", "withdrawn"] = "pending") -> list[dict[str, Any]]:
        with store.read() as tx:
            return queries.approvals(tx, state)

    @api.get("/events")
    def events(
        before: Position | None = None,
        after: Position | None = None,
        limit: int = Query(100, ge=1, le=1000),
        project_id: str | None = None,
        objective_id: str | None = None,
        task_id: str | None = None,
        run_id: str | None = None,
        main: bool = False,
    ) -> list[dict[str, Any]]:
        references = {"project_id": project_id, "objective_id": objective_id, "task_id": task_id, "run_id": run_id}
        with store.read() as tx:
            return queries.events(tx, before, after, limit, main, **references)

    @api.get("/usage")
    def usage(days: int = Query(7, ge=1, le=366)) -> list[dict[str, Any]]:
        since, m = in_seconds(-86400 * days), db.chat_messages.c
        with store.read() as tx:
            answers = tx.find(db.chat_messages, m.role == "agent", m.created_at > since, order=m.created_at)
            return queries.usage(tx, db.runs.c.created_at > since, answers=answers)

    @api.get("/chats")
    def chats() -> list[dict[str, Any]]:
        with store.read() as tx:
            return talks.listed(tx)

    @api.get("/chats/{chat_id}")
    def chat(chat_id: str) -> dict[str, Any]:
        with store.read() as tx:
            return talks.shown(tx, chat_id)

    @api.get("/adapters")
    def adapters() -> list[dict[str, Any]]:
        return queries.adapters()

    @api.get("/stream")
    async def stream(request: Request, after: Position | None = None) -> StreamingResponse:
        """Server-sent events: which objects changed. The client then reads what it currently shows."""
        resume = request.headers.get("last-event-id")
        start = int(resume) if resume and resume.isdigit() else after
        return StreamingResponse(
            _changes(nexus, request, start, stopping),
            media_type="text/event-stream",
            headers={"X-Accel-Buffering": "no"},
        )

    return api


async def _changes(nexus: Nexus, request: Request, cursor: int | None, stopping: threading.Event) -> AsyncIterator[str]:
    def look(since: int) -> tuple[list[dict[str, Any]], dict[str, int]]:
        # Polling, because the CLI and MCP servers write from processes of their own.
        with nexus.store.read() as tx:
            e = db.events.c
            rows = tx.find(db.events, e.id > since, order=e.id, limit=500)
            active = [row for table in PROCESSES for row in tx.find(table, table.c.state != "finished")]
        keys = ("id", "type", "project_id", "objective_id", "task_id", "run_id")
        return [{k: r[k] for k in keys} for r in rows], {r["id"]: r["event_seq"] for r in active}

    def newest() -> int:
        with nexus.store.read() as tx:
            return queries.last_event(tx)

    last = await run_in_threadpool(newest)
    position = last if cursor is None else min(cursor, last)  # another database may stand behind the same address
    seen: dict[str, int] = {}
    silent = 0.0
    yield f"retry: 2000\nid: {position}\nevent: hello\ndata: {{}}\n\n"
    while not (stopping.is_set() or await request.is_disconnected()):
        events, activity = await run_in_threadpool(look, position)
        fresh = {run: seq for run, seq in activity.items() if seen.get(run) != seq}
        seen = activity
        if events or fresh:
            position = events[-1]["id"] if events else position
            yield f"id: {position}\ndata: {json.dumps({'events': events, 'activity': fresh})}\n\n"
            silent = 0.0
        elif silent >= HEARTBEAT:
            yield ": still here\n\n"
            silent = 0.0
        await asyncio.sleep(STREAM_INTERVAL)
        silent += STREAM_INTERVAL


# -- commands ----------------------------------------------------------------------------------------


def _commands(nexus: Nexus) -> APIRouter:
    api = APIRouter(prefix="/api", dependencies=[Depends(usable)])
    done = {"ok": True}
    conversations = talks.Chats(nexus)

    @api.post("/system/pause")
    def pause_system() -> dict[str, Any]:
        return {"ok": True, "paused": nexus.set_paused(True)}

    @api.post("/system/resume")
    def resume_system() -> dict[str, Any]:
        return {"ok": True, "paused": nexus.set_paused(False)}

    @api.post("/chats")
    def start_chat(body: NewChat) -> dict[str, Any]:
        return conversations.start(body.project_id, body.text, body.agent_id)

    @api.patch("/chats/{chat_id}")
    def change_chat(chat_id: str, body: ChatChange) -> dict[str, Any]:
        return conversations.change(chat_id, body.title, body.agent_id)

    @api.delete("/chats/{chat_id}")
    def remove_chat(chat_id: str) -> dict[str, Any]:
        conversations.remove(chat_id)
        return done

    @api.post("/chats/{chat_id}/messages")
    def say(chat_id: str, body: Said) -> dict[str, Any]:
        conversations.say(chat_id, body.text)
        return done

    @api.post("/chats/{chat_id}/{action}")
    def act_on_chat(chat_id: str, action: Literal["stop", "again"]) -> dict[str, Any]:
        (conversations.stop if action == "stop" else conversations.again)(chat_id)
        return done

    @api.post("/proposals/{message_id}")
    def accept_proposal(message_id: str, body: AcceptProposal | None = None) -> dict[str, Any]:
        return conversations.accept(message_id, **(body or AcceptProposal()).model_dump())

    @api.post("/projects")
    def add_project(body: NewProject) -> dict[str, Any]:
        return nexus.add_project(body.path, body.name, body.branch, body.settings, body.create)

    @api.patch("/projects/{project_id}")
    def change_project(project_id: str, body: ProjectChange) -> dict[str, Any]:
        return nexus.update_project(project_id, body.settings, body.branch, body.name, body.path)

    @api.delete("/projects/{project_id}")
    def remove_project(project_id: str) -> dict[str, Any]:
        nexus.remove_project(project_id)
        return done

    @api.post("/projects/{project_id}/objectives")
    def submit(project_id: str, body: NewObjective) -> dict[str, Any]:
        spec = parse_yaml(body.plan_yaml, "YAML") if body.plan_yaml is not None else body.spec or {}
        if "protected_dir" in spec:
            raise NexusError("protected_dir needs the files next to the plan. Hand it in with nexus submit")
        return nexus.create_objective(project_id, spec)

    @api.post("/projects/{project_id}/memory")
    def remember(project_id: str, body: Note) -> dict[str, Any]:
        return nexus.remember(project_id, body.kind, body.text)

    @api.patch("/memory/{memory_id}")
    def edit_memory(memory_id: str, body: NoteChange) -> dict[str, Any]:
        nexus.edit_memory(memory_id, body.text, body.status)
        return done

    @api.post("/objectives/{objective_id}/{action}")
    def act_on_objective(objective_id: str, action: Literal["pause", "resume", "cancel"]) -> dict[str, Any]:
        if action == "cancel":
            nexus.cancel_objective(objective_id)
        else:
            nexus.set_held("objective", objective_id, action == "pause")
        return done

    @api.patch("/tasks/{task_id}")
    def edit_draft(task_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        return nexus.update_draft(task_id, changes)

    @api.post("/tasks/{task_id}/reassign")
    def reassign(task_id: str, body: Assignment) -> dict[str, Any]:
        nexus.reassign_task(task_id, body.agent_id)
        return done

    @api.post("/tasks/{task_id}/retry")
    def retry(task_id: str, body: Instruction) -> dict[str, Any]:
        nexus.retry_task(task_id, body.instruction)
        return done

    @api.post("/tasks/{task_id}/{action}")
    def act_on_task(task_id: str, action: Literal["pause", "resume", "cancel"]) -> dict[str, Any]:
        if action == "cancel":
            nexus.cancel_task(task_id)
        else:
            nexus.set_held("task", task_id, action == "pause")
        return done

    @api.post("/runs/{run_id}/simulate-quota")
    def simulate_quota(run_id: str) -> dict[str, Any]:
        nexus.simulate_quota(run_id)
        return done

    @api.post("/runs/{run_id}/submit")
    def hand_in(run_id: str, body: Submission) -> dict[str, Any]:
        """For work that the user carried elsewhere and back."""
        if len(body.archive_base64) > UPLOAD_LIMIT:
            raise NexusError("The archive is too large")
        changed: list[str] = []
        if body.patch.strip() or body.archive_base64:
            try:
                archive = base64.b64decode(body.archive_base64, validate=True)
            except ValueError as error:
                raise NexusError("This is not a zip file") from error
            changed = nexus.deliver(run_id, body.patch, archive)
        with nexus.store.read() as tx:
            agent_id = tx.get(db.runs, run_id)["agent_id"]
        nexus.submit(run_id, agent_id, body.summary, body.complete)
        return {"ok": True, "changed": changed}

    @api.post("/approvals/{approval_id}")
    def decide(approval_id: str, body: Decision) -> dict[str, Any]:
        nexus.decide(approval_id, body.approve, body.comment)
        return done

    @api.post("/pools")
    def add_pool(body: NewPool) -> dict[str, Any]:
        return nexus.add_pool(body.id, body.provider, body.label, body.billing)

    @api.patch("/pools/{pool_id}")
    def change_pool(pool_id: str, body: PoolChange) -> dict[str, Any]:
        return nexus.update_pool(pool_id, body.label)

    @api.delete("/pools/{pool_id}")
    def remove_pool(pool_id: str) -> dict[str, Any]:
        nexus.remove_pool(pool_id)
        return done

    @api.post("/pools/{pool_id}/authorize")
    def authorize(pool_id: str, body: Amount) -> dict[str, Any]:
        nexus.authorize_spending(pool_id, body.usd)
        return done

    @api.post("/pools/{pool_id}/available")
    def mark_available(pool_id: str) -> dict[str, Any]:
        nexus.mark_pool_available(pool_id)
        return done

    @api.post("/agents")
    def add_agent(body: NewAgent) -> dict[str, Any]:
        nexus.add_agent(
            body.id, body.adapter, body.pool_id, body.name, body.capabilities, body.config, body.max_parallel,
            body.priority,
        )  # fmt: skip
        return queries.agent(nexus.probe_agent(body.id))

    @api.post("/agents/detect")
    def detect() -> list[dict[str, Any]]:
        return [queries.agent(row) for row in nexus.register_installed()]

    @api.patch("/agents/{agent_id}")
    def change_agent(agent_id: str, body: AgentChange) -> dict[str, Any]:
        changes = body.model_dump(exclude_none=True)
        if "config" in changes:
            # Only what is named here changes: reading an agent hides some values, so nobody can send them all back.
            with nexus.store.read() as tx:
                stored = tx.get(db.agents, agent_id)["config"]
            changes["config"] = {k: v for k, v in {**stored, **changes["config"]}.items() if v is not None}
        return queries.agent(nexus.update_agent(agent_id, **changes))

    @api.delete("/agents/{agent_id}")
    def remove_agent(agent_id: str) -> dict[str, Any]:
        nexus.remove_agent(agent_id)
        return done

    @api.post("/agents/{agent_id}/probe")
    def probe(agent_id: str) -> dict[str, Any]:
        return queries.agent(nexus.probe_agent(agent_id))

    return api
