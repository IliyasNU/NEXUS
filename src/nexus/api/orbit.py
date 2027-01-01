"""A revocable read-only projection for the local ORBIT assistant."""

from __future__ import annotations

import hashlib
import hmac
from typing import Any

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from .. import db, queries
from ..service import Nexus

ORIGIN = "http://localhost:8000"
STATUS = "/orbit/v1/status"
CORS = {
    "Access-Control-Allow-Origin": ORIGIN,
    "Access-Control-Allow-Methods": "GET",
    "Access-Control-Allow-Headers": "X-Orbit-Key",
    "Cache-Control": "no-store",
    "Vary": "Origin",
}


def router(nexus: Nexus) -> APIRouter:
    api = APIRouter()

    @api.get("/api/orbit")
    def connection() -> dict[str, str | None]:
        project_id, _ = nexus.orbit_access()
        with nexus.store.read() as tx:
            project = tx.maybe(db.projects, project_id)
        return {"project_id": project_id if project else None}

    @api.post("/api/orbit/{project_id}")
    def connect(project_id: str) -> dict[str, str]:
        return {"key": nexus.connect_orbit(project_id)}

    @api.delete("/api/orbit")
    def disconnect() -> dict[str, bool]:
        nexus.disconnect_orbit()
        return {"ok": True}

    @api.options(STATUS)
    def preflight(request: Request) -> Response:
        if request.headers.get("origin") != ORIGIN or request.headers.get("access-control-request-method") != "GET":
            return Response(status_code=403)
        return Response(status_code=204, headers=CORS)

    @api.get(STATUS)
    def status(request: Request) -> Response:
        if request.headers.get("origin") != ORIGIN:
            return Response(status_code=403)
        key = request.headers.get("x-orbit-key", "")
        project_id, digest = nexus.orbit_access()
        denied = Response(status_code=403, headers=CORS)
        if not key or not project_id or not hmac.compare_digest(hashlib.sha256(key.encode()).hexdigest(), digest):
            return denied
        with nexus.store.read() as tx:
            project = tx.maybe(db.projects, project_id)
            if not project:
                return denied
            o = db.objectives.c
            goals = queries.objectives(tx, o.project_id == project_id, order=o.updated_at.desc(), limit=20)
            runs = tx.find(db.runs, db.runs.c.objective_id.in_([g["id"] for g in goals]), db.runs.c.state != "finished")
            items: list[dict[str, Any]] = []
            for goal in goals:
                items.append(
                    {
                        "id": goal["id"],
                        "title": goal["title"],
                        "state": goal["state"],
                        "held": goal["held"],
                        "branch": goal["published_branch"],
                        "done": goal["tasks"].get("done", 0),
                        "total": sum(goal["tasks"].values()),
                        "agents": sorted(
                            {r["agent_id"] for r in runs if r["objective_id"] == goal["id"] and r["agent_id"]}
                        ),
                    }
                )
            return JSONResponse({"project": project["name"], "id": project_id, "goals": items}, headers=CORS)

    return api
