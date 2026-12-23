"""The API. Handlers translate HTTP into commands (service.py) and read models (queries.py)."""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, FastAPI, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from starlette.requests import HTTPConnection
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .. import __version__, bundle, db, isolation, messages, queries
from ..engine.engine import daemon_running
from ..plan import parse_yaml
from ..report import objective_report
from ..service import Forbidden, Nexus
from ..util import Conflict, NexusError, NotFound, in_seconds
from .security import COOKIE, Gate

STREAM_INTERVAL = 0.4
HEARTBEAT = 15.0
UPLOAD_LIMIT = 40 * 1024 * 1024
# Everything the dashboard needs comes from NEXUS itself. Next.js puts its start data into inline scripts.
CONTENT_POLICY = (
    "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
    "frame-ancestors 'none'"
)


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(Body):
    token: str


class NewProject(Body):
    path: str
    name: str | None = None
    branch: str | None = None
    settings: dict[str, Any] = {}


class NewObjective(Body):
    spec: dict[str, Any] | None = None
    plan_yaml: str | None = None


class NewPool(Body):
    id: str
    provider: str
    label: str
    billing: str = "subscription"


class NewAgent(Body):
    id: str
    adapter: str
    pool_id: str
    name: str | None = None
    capabilities: list[str] | None = None
    config: dict[str, Any] = {}
    max_parallel: int = 1
    priority: int = 0


class AgentChange(Body):
    name: str | None = None
    capabilities: list[str] | None = None
    config: dict[str, Any] | None = None
    enabled: bool | None = None
    max_parallel: int | None = None
    priority: int | None = None


class Decision(Body):
    approve: bool
    comment: str = ""


class Note(Body):
    kind: str = "note"
    text: str


class NoteChange(Body):
    text: str | None = None
    status: str | None = None


class Submission(Body):
    summary: str
    complete: bool = True
    patch: str = ""
    archive_base64: str = ""


def create_app(nexus: Nexus, hosts: set[str] | None = None, static: Path | None = None) -> FastAPI:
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
        return _problem(422, f"{'.'.join(map(str, first['loc']))}: {first['msg']}")

    @app.post("/api/session")
    def login(body: Login, request: Request) -> Response:
        if not gate.valid_token(body.token.strip()):
            return _problem(401, "wrong token", "Неверный ключ доступа")
        response = JSONResponse({"ok": True})
        secure = request.url.scheme == "https"
        response.set_cookie(
            COOKIE, gate.session, httponly=True, samesite="strict", secure=secure, max_age=90 * 86400, path="/"
        )
        return response

    app.include_router(_reading(nexus))
    app.include_router(_commands(nexus))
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
        private = path.startswith("/api/") and path != "/api/session"

        async def with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("Referrer-Policy", "no-referrer")
                headers.setdefault("X-Frame-Options", "DENY")
                headers.setdefault("Content-Security-Policy", CONTENT_POLICY)
                if path.startswith("/api/"):
                    headers.setdefault("Cache-Control", "no-store")
            await send(message)

        app = self.app
        if refused := self.gate.refusal(connection):
            app = _problem(*refused)
        elif private and not self.gate.knows(connection):
            app = _problem(401, "sign in first", "Сначала войдите: ссылку покажет команда nexus link")
        await app(scope, receive, with_headers)


def _problem(status: int, detail: str, message: str | None = None) -> JSONResponse:
    return JSONResponse({"error": {"message": message or detail, "detail": detail}}, status)


# -- reading -----------------------------------------------------------------------------------------


def _reading(nexus: Nexus) -> APIRouter:
    api = APIRouter(prefix="/api")
    store = nexus.store

    @api.get("/state")
    def state() -> dict[str, Any]:
        with store.read() as tx:
            found = queries.overview(tx)
        works, why = isolation.works()
        found["system"] = {
            "version": __version__,
            "running": daemon_running(nexus.config.home),
            "isolation": {"mode": nexus.config.isolation, "works": works, "detail": why},
            "max_parallel_runs": nexus.config.max_parallel_runs,
            "quota_soft_limit": nexus.config.quota_soft_limit,
        }
        return found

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
    def run_events(run_id: str, after: int = 0, limit: int = Query(500, le=2000)) -> list[dict[str, Any]]:
        with store.read() as tx:
            return queries.run_events(tx, run_id, after, limit)

    @api.get("/runs/{run_id}/log")
    def run_log(run_id: str, stream: Literal["stdout", "stderr"] = "stdout", tail: int = 100_000) -> PlainTextResponse:
        with store.read() as tx:
            tx.get(db.runs, run_id)
        path = nexus.config.runs / run_id / f"{stream}.log"
        if not path.exists():
            return PlainTextResponse("")
        with open(path, "rb") as handle:
            handle.seek(max(0, path.stat().st_size - max(0, min(tail, 5_000_000))))
            return PlainTextResponse(handle.read().decode("utf-8", errors="replace"))

    @api.get("/runs/{run_id}/bundle")
    def run_bundle(run_id: str) -> Response:
        """The brief and the files of a task that somebody outside of NEXUS works on."""
        with store.read() as tx:
            row = tx.get(db.runs, run_id)
        if row["executor"] != "external" or row["state"] != "running":
            raise Conflict("Only a task that was handed out by hand can receive files")
        headers = {"Content-Disposition": f'attachment; filename="nexus-{run_id}.zip"'}
        return Response(bundle.export(Path(row["workspace"])), media_type="application/zip", headers=headers)

    @api.get("/handoffs/{handoff_id}")
    def handoff(handoff_id: str) -> dict[str, Any]:
        with store.read() as tx:
            return queries.brief(tx, handoff_id)

    @api.get("/diff/{kind}/{row_id}")
    def diff(kind: Literal["objective", "task", "run", "checkpoint"], row_id: str, path: str | None = None) -> Any:
        """What an objective, a task, a run or a single checkpoint changed."""
        with store.read() as tx:
            project_id, old, new = queries.change_range(tx, kind, row_id)
        return queries.changes(nexus.hub(project_id), old, new, path)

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
        before: int | None = None,
        after: int | None = None,
        limit: int = Query(100, le=1000),
        project_id: str | None = None,
        objective_id: str | None = None,
        task_id: str | None = None,
        run_id: str | None = None,
    ) -> list[dict[str, Any]]:
        references = {"project_id": project_id, "objective_id": objective_id, "task_id": task_id, "run_id": run_id}
        with store.read() as tx:
            return queries.events(tx, before, after, limit, **references)

    @api.get("/usage")
    def usage(days: int = Query(7, ge=1, le=366)) -> list[dict[str, Any]]:
        with store.read() as tx:
            return queries.usage(tx, db.runs.c.created_at > in_seconds(-86400 * days))

    @api.get("/adapters")
    def adapters() -> list[dict[str, Any]]:
        return queries.adapters()

    @api.get("/stream")
    async def stream(request: Request, after: int | None = None) -> StreamingResponse:
        """Server-sent events: which objects changed. The client then reads what it currently shows."""
        resume = request.headers.get("last-event-id")
        start = int(resume) if resume and resume.isdigit() else after
        return StreamingResponse(
            _changes(nexus, request, start), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
        )

    return api


async def _changes(nexus: Nexus, request: Request, cursor: int | None) -> AsyncIterator[str]:
    def look(since: int) -> tuple[list[dict[str, Any]], dict[str, int]]:
        # Polling, because the CLI and MCP servers write from processes of their own.
        with nexus.store.read() as tx:
            e = db.events.c
            rows = tx.find(db.events, e.id > since, order=e.id, limit=500)
            active = tx.find(db.runs, db.runs.c.state != "finished")
        keys = ("id", "type", "project_id", "objective_id", "task_id", "run_id")
        return [{k: r[k] for k in keys} for r in rows], {r["id"]: r["event_seq"] for r in active}

    def newest() -> int:
        with nexus.store.read() as tx:
            return queries.last_event(tx)

    position = await run_in_threadpool(newest) if cursor is None else cursor
    seen: dict[str, int] = {}
    silent = 0.0
    yield f"retry: 2000\nid: {position}\nevent: hello\ndata: {{}}\n\n"
    while not await request.is_disconnected():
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
    api = APIRouter(prefix="/api")
    done = {"ok": True}

    @api.post("/projects")
    def add_project(body: NewProject) -> dict[str, Any]:
        return nexus.add_project(body.path, body.name, body.branch, body.settings)

    @api.patch("/projects/{project_id}")
    def change_project(project_id: str, settings: dict[str, Any]) -> dict[str, Any]:
        return nexus.update_project(project_id, settings)

    @api.post("/projects/{project_id}/objectives")
    def submit(project_id: str, body: NewObjective) -> dict[str, Any]:
        spec = parse_yaml(body.plan_yaml, "YAML") if body.plan_yaml is not None else body.spec or {}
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
    def reassign(task_id: str, body: dict[str, str | None]) -> dict[str, Any]:
        nexus.reassign_task(task_id, body.get("agent_id"))
        return done

    @api.post("/tasks/{task_id}/retry")
    def retry(task_id: str, body: dict[str, str]) -> dict[str, Any]:
        nexus.retry_task(task_id, body.get("instruction", ""))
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
            except binascii.Error as error:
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

    @api.post("/pools/{pool_id}/authorize")
    def authorize(pool_id: str, body: dict[str, float]) -> dict[str, Any]:
        nexus.authorize_spending(pool_id, body["usd"])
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

    @api.post("/agents/{agent_id}/probe")
    def probe(agent_id: str) -> dict[str, Any]:
        return queries.agent(nexus.probe_agent(agent_id))

    return api
