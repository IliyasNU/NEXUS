"""An agent that fetches its work itself, over a real MCP connection to `nexus mcp`."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from mcp import Client, StdioServerParameters

from lab import Lab
from nexus import db
from nexus.mcp_server import create

TASK = {
    "key": "hi", "title": "Say hi", "description": "Create hi.txt",
    "checks": [{"id": "hi", "run": "grep -q hi hi.txt"}],
    "criteria": [{"id": "hi", "text": "hi.txt says hi", "check": "hi"}],
}  # fmt: skip


@pytest.fixture
def lab(tmp_path, database_url):
    lab = Lab(tmp_path / "home", database_url)
    lab.nexus.add_pool("cursor", "cursor", "Cursor plan")
    lab.nexus.add_agent("cursor", "mcp", "cursor", capabilities=["work"])
    return lab


@pytest.fixture
def daemon(lab):
    stop = threading.Event()
    thread = threading.Thread(target=lab.engine.run_forever, args=(stop,))
    thread.start()
    yield
    stop.set()
    thread.join(10)


def connection(lab: Lab, agent: str = "cursor") -> StdioServerParameters:
    env = {**os.environ, "NEXUS_HOME": str(lab.config.home), "NEXUS_DATABASE_URL": lab.config.db_url}
    return StdioServerParameters(command=sys.executable, args=["-m", "nexus", "mcp", "--agent", agent], env=env)


async def call(client: Client, tool: str, **arguments: Any) -> Any:
    result = await client.call_tool(tool, arguments)
    text = result.content[0].text
    if result.is_error:
        raise RuntimeError(text)
    try:
        return json.loads(text)
    except ValueError:
        return text


def wait(lab: Lab, done, timeout: float = 20):
    deadline = time.monotonic() + timeout
    while not (value := done()):
        assert time.monotonic() < deadline, lab.describe()
        time.sleep(0.05)
    return value


def test_claim_work_and_submit(lab, daemon, user_repo):
    project = lab.nexus.add_project(user_repo)
    lab.nexus.create_objective(project["id"], {"title": "Greeting", "tasks": [TASK]})
    wait(lab, lambda: lab.task("hi")["state"] == "ready")

    async def session() -> None:
        async with Client(connection(lab)) as client:
            available = (await call(client, "list_tasks"))["available"]
            assert [t["title"] for t in available] == ["Say hi"]
            work = await call(client, "claim_task", task_id=available[0]["task_id"])
            assert "hi.txt says hi" in work["brief"]
            with pytest.raises(RuntimeError, match="not available"):
                await call(client, "claim_task", task_id=available[0]["task_id"])

            # Handed in too early: the checks notice, and the task can be claimed again with what is known.
            Path(work["workspace"], "hi.txt").write_text("hello")
            await call(client, "record_decision", run_id=work["run_id"], text="Greetings are lower case")
            await call(client, "report_progress", run_id=work["run_id"], text="Wrote the file")
            await call(client, "submit_result", run_id=work["run_id"], summary="Done")
            while not (available := (await call(client, "list_tasks"))["available"]):
                await asyncio.sleep(0.1)
            again = await call(client, "claim_task", task_id=available[0]["task_id"])
            assert "[NOT YET] **hi**" in again["brief"] and "Greetings are lower case" in again["brief"]
            assert Path(again["workspace"], "hi.txt").read_text() == "hello"
            assert (await call(client, "get_brief", run_id=again["run_id"])) == again
            Path(again["workspace"], "hi.txt").write_text("hi")
            await call(client, "submit_result", run_id=again["run_id"], summary="Fixed")
            with pytest.raises(RuntimeError, match="is finished|is over. The task goes on as"):
                await call(client, "report_progress", run_id=work["run_id"], text="Still here")

    asyncio.run(session())
    wait(lab, lambda: lab.approval("accept"))
    assert lab.rows(db.memory)[0]["author"] == "cursor"


def test_no_tool_decides_for_the_user(lab):
    tools = {t.name for t in asyncio.run(create(lab.nexus, "cursor").list_tools())}
    assert tools == {
        "list_tasks", "claim_task", "get_brief", "report_progress", "record_decision", "submit_result",
        "project_notes", "status", "propose_objective",
    }  # fmt: skip


def test_proposals_wait_for_the_user(lab, daemon, user_repo):
    lab.agent("worker", recipe="files", files={"hi": {"hi.txt": "hi"}})
    project = lab.nexus.add_project(user_repo)

    async def propose() -> dict:
        async with Client(create(lab.nexus, "cursor"), raise_exceptions=True) as client:
            sneaky = {**TASK, "review": False, "agent": "worker"}
            return await call(
                client, "propose_objective", project=project["name"], title="Greeting", description="", tasks=[sneaky]
            )

    objective = asyncio.run(propose())
    time.sleep(0.3)
    assert lab.objective(objective["objective_id"])["state"] == "plan_review" and lab.runs() == []
    assert lab.task("hi")["pinned_agent"] is None
    lab.nexus.decide(lab.approval("plan")["id"], True)
    wait(lab, lambda: lab.approval("accept"))


def test_other_agents_runs_are_out_of_reach(lab, daemon, user_repo):
    lab.nexus.add_agent("other", "mcp", "cursor", capabilities=["work"])
    project = lab.nexus.add_project(user_repo)
    lab.nexus.create_objective(project["id"], {"title": "Greeting", "tasks": [TASK]})
    wait(lab, lambda: lab.task("hi")["state"] == "ready")
    run = lab.nexus.claim_task("other", lab.task("hi")["id"])

    async def meddle() -> None:
        async with Client(create(lab.nexus, "cursor")) as client:
            for tool, more in (
                ("submit_result", {"summary": "x"}),
                ("report_progress", {"text": "x"}),
                ("get_brief", {}),
            ):
                with pytest.raises(RuntimeError, match="has no run"):
                    await call(client, tool, run_id=run["id"], **more)

    asyncio.run(meddle())


def unavailable():
    raise OSError("the database is not awake yet")


def test_silent_agent_loses_the_task_but_not_its_work(lab, user_repo, monkeypatch):
    project = lab.nexus.add_project(user_repo)
    lab.nexus.create_objective(project["id"], {"title": "Greeting", "tasks": [TASK]})
    lab.run_until(lambda: lab.task("hi")["state"] == "ready")
    run = lab.nexus.claim_task("cursor", lab.task("hi")["id"])
    run = lab.run_until(lambda: next((r for r in lab.runs() if r["state"] == "running"), None))
    Path(run["workspace"], "half.txt").write_text("half")
    with lab.store.write() as tx:
        tx.update(db.runs, run["id"], lease_until="2020-01-01T00:00:00.000000Z")
    lab.engine._clock -= 7200  # as if the computer had slept for two hours, in which nobody could report
    with monkeypatch.context() as patch, pytest.raises(OSError, match="not awake yet"):
        patch.setattr(lab.store, "write", unavailable)
        lab.engine.tick()
    lab.engine.tick()
    assert lab.runs()[0]["state"] == "running"
    with lab.store.write() as tx:
        tx.update(db.runs, run["id"], lease_until="2020-01-01T00:00:00.000000Z")
    lab.run_until(lambda: lab.task("hi")["state"] == "ready")
    assert lab.runs()[0]["outcome"] == "expired"
    lab.agent("beta", capabilities=["work"], recipe="files", files={"hi": {"hi.txt": "hi"}})
    lab.run_until(lambda: lab.approval("accept"))
    head = lab.task("hi")["result_commit"]
    assert {"half.txt", "hi.txt"} <= set(lab.nexus.hub(project["id"]).files(head))
