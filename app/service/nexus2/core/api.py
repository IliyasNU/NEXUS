"""The HTTP side of the contract. Every handler is `async`, so that only one thread touches the database."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from starlette.exceptions import HTTPException

from .. import __version__
from ..adapters.programs import billing_keys
from .commands import Commands, known_agent
from .engine import Engine
from .security import same
from .store import Store
from .stream import Hub
from .types import AGENTS, Adapters, Probe
from .util import AppError

log = logging.getLogger("nexus2")


class Body(BaseModel):
    @field_validator("*", mode="after")
    @classmethod
    def _can_be_stored(cls, value: Any) -> Any:
        if isinstance(value, str):
            value.encode()  # half of a surrogate pair is not text
        return value


class NewProject(Body):
    path: str = Field(max_length=32_767)


class NewChat(Body):
    project_id: str
    agent: str


class ChatChange(Body):
    title: str | None = None
    archived: bool | None = None
    agent: str | None = None


class AutoContinue(Body):
    on: bool
    share: float = Field(0.5, gt=0, le=1)


class NewMessage(Body):
    client_id: str = Field(min_length=1, max_length=200)
    text: str
    mode: Literal["now", "queue"]


class Undo(Body):
    turn_id: str
    skip_conflicts: bool = False


class Switch(Body):
    to: str
    card: dict[str, Any]


class Answer(Body):
    answer: Literal["once", "project", "no"]
    note: str = Field("", max_length=10_000)


class Settings(Body):
    check_updates: bool | None = None
    theme: Literal["system", "light", "dark"] | None = None


class Service:
    """Everything one request may need."""

    def __init__(self, store: Store, adapters: Adapters, data: Path, user_key: str) -> None:
        self.store = store
        self.adapters = adapters
        self.runs = data / "runs"
        self.hub = Hub(store)
        self.commands = Commands(store, data)
        self.engine = Engine(store, self.hub, adapters, self.runs, self._ready)
        self.user_key = user_key
        self.probes: dict[str, Probe] = {}

    def _ready(self, agent: str) -> bool:
        probe = self.probes.get(agent)
        return bool(probe and probe.installed and probe.signed_in)

    async def check_agents(self) -> None:
        async def check(agent: str) -> None:
            try:
                self.probes[agent] = await self.adapters.probe(agent)
            except Exception:
                self.probes[agent] = Probe(installed=False, missing=["probe_failed"])

        await asyncio.gather(*map(check, AGENTS))

    async def read_limits(self) -> None:
        """Costs nothing and may take seconds, so nobody waits for it."""
        for agent in AGENTS:
            try:
                windows = await self.adapters.limits(agent)
            except Exception:
                log.exception("the limits could not be read")
                continue
            if windows is not None:
                self.commands.keep_limits(agent, [asdict(window) for window in windows])

    def agents(self) -> list[dict[str, Any]]:
        return [
            {"id": agent, "title": title, **asdict(self.probes.get(agent, Probe(installed=False))),
             "limits": self.commands.limits(agent)}
            for agent, title in AGENTS.items()
        ]  # fmt: skip


def build(service: Service, web: Path | None) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)  # the pages of FastAPI load scripts from a CDN
    commands, engine = service.commands, service.engine

    async def user_only(x_user_key: Annotated[str, Header()] = "") -> None:
        if not same(x_user_key, service.user_key):
            raise AppError(403, "user_key_required", "Это может сделать только пользователь в окне NEXUS.")

    user = [Depends(user_only)]

    @app.exception_handler(AppError)
    async def known(_: Request, error: AppError) -> JSONResponse:
        return JSONResponse(error.body(), error.status)

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, error: RequestValidationError) -> JSONResponse:
        fields = [".".join(map(str, e["loc"][1:])) for e in error.errors()]
        return JSONResponse(AppError(422, "invalid", "Запрос составлен неверно.", fields=fields).body(), 422)

    @app.exception_handler(HTTPException)
    async def http(_: Request, error: HTTPException) -> JSONResponse:
        return JSONResponse(AppError(error.status_code, "not_found", "Такого адреса нет.").body(), error.status_code)

    @app.exception_handler(Exception)
    async def unknown(_: Request, error: Exception) -> JSONResponse:
        return JSONResponse(AppError(500, "internal", "Внутренняя ошибка NEXUS. Подробности в журнале.").body(), 500)

    @app.get("/api/state")
    async def state() -> Any:
        running = {"version": __version__, "seq": service.store.last_seq(), "billing_keys": billing_keys()}
        return {**commands.overview(), "agents": service.agents(), "service": running}

    @app.post("/api/projects")
    async def open_project(body: NewProject) -> Any:
        return commands.open_project(body.path)

    @app.post("/api/projects/{project_id}/trust", dependencies=user)
    async def trust(project_id: str) -> Any:
        project = commands.trust(project_id)
        engine.in_background(engine.warm(project_id))
        return project

    @app.post("/api/chats")
    async def new_chat(body: NewChat) -> Any:
        return commands.new_chat(body.project_id, body.agent)

    @app.patch("/api/chats/{chat_id}")
    async def change_chat(chat_id: str, body: ChatChange) -> Any:
        return commands.change_chat(chat_id, body.title, body.archived, body.agent)

    @app.put("/api/chats/{chat_id}/auto-continue", dependencies=user)
    async def auto_continue(chat_id: str, body: AutoContinue) -> Any:
        return commands.auto_continue(chat_id, body.on, body.share)

    @app.delete("/api/chats/{chat_id}")
    async def delete_chat(chat_id: str) -> Any:
        return commands.delete_chat(chat_id)

    @app.post("/api/chats/{chat_id}/restore")
    async def restore_chat(chat_id: str) -> Any:
        return commands.restore_chat(chat_id)

    @app.get("/api/chats/{chat_id}/events")
    async def events(chat_id: str, before: int | None = None, limit: Annotated[int, Query(ge=1, le=1000)] = 100) -> Any:
        found, more = commands.events(chat_id, before, limit)
        return {"events": found, "has_more": more}

    @app.post("/api/chats/{chat_id}/messages")
    async def say(chat_id: str, body: NewMessage) -> Any:
        agent = commands.agent_of(chat_id)
        steers = service.probes.get(agent, Probe(installed=False)).steer == "native"
        answer = commands.say(chat_id, body.client_id, body.text, body.mode, steers)
        engine.kick(chat_id)
        return answer

    @app.delete("/api/chats/{chat_id}/messages/{message_id}")
    async def unqueue(chat_id: str, message_id: str) -> Any:
        answer = commands.unqueue(chat_id, message_id)
        engine.kick(chat_id)
        return answer

    @app.post("/api/chats/{chat_id}/stop")
    async def stop(chat_id: str) -> Any:
        await engine.stop(chat_id)
        return {}

    @app.post("/api/chats/{chat_id}/continue")
    async def go_on(chat_id: str) -> Any:
        engine.go_on(chat_id)
        return {}

    @app.get("/api/chats/{chat_id}/changes")
    async def changes(chat_id: str, turn: str | None = None) -> Any:
        return await engine.changes(chat_id, turn)

    @app.post("/api/chats/{chat_id}/undo", dependencies=user)
    async def undo(chat_id: str, body: Undo) -> Any:
        return await engine.undo(chat_id, body.turn_id, body.skip_conflicts)

    @app.get("/api/chats/{chat_id}/handoff")
    async def handoff(chat_id: str, to: str) -> Any:
        known_agent(to)
        return engine.handoff(chat_id, to)

    @app.post("/api/chats/{chat_id}/switch", dependencies=user)
    async def switch(chat_id: str, body: Switch) -> Any:
        known_agent(body.to)
        await engine.switch(chat_id, body.to, body.card)
        return commands.chat(chat_id)

    @app.post("/api/permissions/{permission_id}", dependencies=user)
    async def answer(permission_id: str, body: Answer) -> Any:
        engine.pass_on(commands.answer(permission_id, body.answer, body.note))
        return {}

    @app.post("/api/agents/check")
    async def check_agents() -> Any:
        await service.check_agents()
        engine.in_background(service.read_limits())
        return {"agents": service.agents()}

    @app.get("/api/settings")
    async def settings() -> Any:
        return commands.settings()

    @app.patch("/api/settings", dependencies=user)
    async def change_settings(body: Settings) -> Any:
        return commands.change_settings(body.model_dump(exclude_none=True))

    @app.get("/api/stream")
    async def stream(after: Annotated[int, Query(ge=0)] = 0) -> StreamingResponse:
        follow: AsyncIterator[bytes] = service.hub.follow(after)
        return StreamingResponse(follow, media_type="text/event-stream")

    @app.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    async def nothing(rest: str) -> Any:
        raise AppError(404, "not_found", "Такого адреса нет.")

    if web and web.is_dir():
        app.mount("/", StaticFiles(directory=web, html=True))
    return app
