"""The HTTP API: who gets in, what can be done, and what the stream reports."""

from __future__ import annotations

import base64
import errno
import io
import json
import re
import threading
import time
import zipfile
from pathlib import Path

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient

from conftest import run_git
from lab import Lab
from nexus import db, demo
from nexus.api import app as app_module
from nexus.api.app import create_app


@pytest.fixture
def lab(tmp_path, database_url):
    return Lab(tmp_path / "home", database_url)


@pytest.fixture
def api(lab):
    client = TestClient(create_app(lab.nexus), base_url="http://localhost:8787")
    client.headers["Authorization"] = f"Bearer {lab.config.token()}"
    return client


# -- access ----------------------------------------------------------------------------------------


def test_nothing_without_the_token(lab):
    client = TestClient(create_app(lab.nexus), base_url="http://localhost:8787")
    assert client.get("/api/state").status_code == 401
    assert client.get("/api/openapi.json").status_code == 401
    wrong = client.get("/api/state", headers={"Authorization": "Bearer wrong"})
    assert wrong.status_code == 401 and wrong.json()["error"]["message"] == "Неверный ключ доступа"


def test_the_key_counts_in_a_header_only(lab):
    """Browsers send cookies to every port of this machine, so to the programs of agents as well."""
    client = TestClient(create_app(lab.nexus), base_url="http://localhost:8787")
    key = lab.config.token()
    right = client.get("/api/state", headers={"Authorization": f"Bearer {key}"})
    assert right.status_code == 200 and "set-cookie" not in right.headers
    client.cookies.update({"nexus_session": key, "token": key, "Authorization": f"Bearer {key}"})
    assert client.get("/api/state").status_code == client.get(f"/api/state?token={key}").status_code == 401


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({"host": "attacker.example"}, 421),  # DNS rebinding
        ({"origin": "http://attacker.example"}, 403),
        ({"origin": "http://localhost:3000"}, 403),  # another local program
        ({"origin": "null"}, 403),
        ({"content-type": "text/plain"}, 415),  # what a form on a foreign page can send without asking
        ({"origin": "http://localhost:8787"}, 400),  # accepted, and then refused for its content
    ],
)
def test_changes_from_other_web_pages_are_refused(api, headers, status):
    body = json.dumps({"path": "/nowhere"})
    response = api.post("/api/projects", content=body, headers={"content-type": "application/json", **headers})
    assert response.status_code == status


def test_lists_in_lists_without_end_are_refused(api, lab):
    """Up to some depth they could be stored, and from then on no page could be shown any more."""
    lab.nexus.add_pool("a", "one", "Plan A", "none")
    agent = '{"id": "a%d", "adapter": "mock", "pool_id": "a", "config": {"behaviour": {"files": %s}}}'
    for depth, status in ((5, 200), (300, 400), (900, 400), (5_000, 400), (50_000, 400)):
        body = agent % (depth, "[" * depth + "]" * depth)
        response = api.post("/api/agents", content=body, headers={"content-type": "application/json"})
        assert response.status_code == status, depth
        assert api.get("/api/state").status_code == 200, depth


def test_errors_are_explained_in_russian(api):
    response = api.post("/api/projects", json={"path": "/nowhere"})
    assert response.json()["error"] == {
        "message": "/nowhere: такого каталога нет",
        "detail": "/nowhere is not a directory",
    }
    assert api.get("/api/objectives/obj_x").status_code == 404
    bad = api.post("/api/projects", json={"path": "/x", "typo": 1})
    assert bad.status_code == 422 and "typo" in bad.json()["error"]["message"]


def test_the_files_of_a_result_can_be_looked_at_before_it_is_accepted(api, lab, user_repo):
    (user_repo / ".gitattributes").write_text("tests export-ignore\n")  # not for the archives of the project itself
    (user_repo / "logo.png").write_bytes(b"\x89PNG old")
    run_git(user_repo, "add", "-A")
    run_git(user_repo, "commit", "-qm", "logo")
    lab.nexus.add_pool("chat", "openai", "Chat", "none")
    lab.nexus.add_agent("dots", "manual", "chat")
    tasks = [{"key": "logo", "title": "New logo", "agent": "dots", "checks": [{"id": "a", "run": "true"}]}]
    project = lab.nexus.add_project(user_repo)
    objective = lab.nexus.create_objective(project["id"], {"title": "Logo", "tasks": [{**tasks[0], "review": False}]})
    run = lab.run_until(lambda: next((r for r in lab.runs() if r["state"] == "running"), None))
    picture = b"\x89PNG\r\n\x1a\n\0\xff" + bytes(range(256)) * 9000  # more than one piece
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as packed:
        packed.writestr("logo.png", picture)
        packed.writestr("tests/имя с пробелом.txt", "x")
    lab.nexus.deliver(run["id"], archive=archive.getvalue())
    lab.nexus.submit(run["id"], "dots", "done")
    lab.until_objective(objective["id"], "acceptance")

    here = f"/api/file/objective/{objective['id']}"
    after = api.get(here, params={"path": "logo.png"})
    assert after.content == picture and after.headers["content-type"] == "application/octet-stream"
    assert after.headers["content-disposition"] == "attachment"  # a page written by an agent must not open as ours
    assert api.get(here, params={"path": "logo.png", "before": True}).content == b"\x89PNG old"
    assert api.get(here, params={"path": "tests/имя с пробелом.txt"}).content == b"x"
    for wrong in ("nothing.txt", "tests", "", "../../nexus.db", "/etc/passwd"):
        assert api.get(here, params={"path": wrong}).status_code in (400, 404), wrong
    whole = api.get(f"/api/archive/objective/{objective['id']}")
    names = zipfile.ZipFile(io.BytesIO(whole.content)).namelist()
    assert {"README.md", "logo.png", "tests/имя с пробелом.txt"} <= set(names)
    assert api.get("/api/archive/run/run_x").status_code == 404


def test_agents_pools_and_projects_can_be_changed_and_removed(api, lab, user_repo):
    lab.agent("alpha")
    project = lab.nexus.add_project(user_repo)
    changed = api.patch(
        "/api/agents/alpha", json={"config": {"model": "big"}, "capabilities": ["work", "python"]}
    ).json()
    assert changed["config"]["model"] == "big" and "python" in changed["capabilities"]
    assert "model" not in api.patch("/api/agents/alpha", json={"config": {"model": None}}).json()["config"]
    assert api.patch("/api/pools/pool-alpha", json={"label": "Plan"}).json()["label"] == "Plan"
    assert api.patch(f"/api/projects/{project['id']}", json={"name": "shop"}).json()["name"] == "shop"
    refused = api.request("DELETE", "/api/pools/pool-alpha", json={})
    assert refused.status_code == 409 and "alpha" in refused.json()["error"]["message"]
    for path in ("agents/alpha", "pools/pool-alpha", f"projects/{project['id']}"):
        assert api.request("DELETE", f"/api/{path}", json={}).json() == {"ok": True}
        assert api.request("DELETE", f"/api/{path}", json={}).status_code == 404
    state = api.get("/api/state").json()
    assert (state["agents"], state["pools"], state["projects"]) == ([], [], [])


# -- the whole way through ----------------------------------------------------------------------------


def test_from_project_to_accepted_result(api, lab, user_repo):
    """What the dashboard does, using nothing but the API."""
    for body in (
        {"id": "a", "provider": "one", "label": "Plan A", "billing": "none"},
        {"id": "b", "provider": "two", "label": "Plan B", "billing": "none"},
    ):
        assert api.post("/api/pools", json=body).status_code == 200
    cut_off = {"behaviour": {"stop": {"after": 2, "how": "quota"}}}
    first = {"id": "alpha", "adapter": "mock", "pool_id": "a", "priority": 1, "config": cut_off}
    assert api.post("/api/agents", json=first).json()["health"] == "ready"
    api.post("/api/agents", json={"id": "beta", "adapter": "mock", "pool_id": "b"})
    project = api.post("/api/projects", json={"path": str(user_repo)}).json()
    spec = demo.objective().model_dump()
    objective_id = api.post(f"/api/projects/{project['id']}/objectives", json={"spec": spec}).json()["id"]
    lab.until_objective(objective_id, "acceptance")

    state = api.get("/api/state").json()
    assert [o["state"] for o in state["objectives"]] == ["acceptance"]
    assert {p["id"]: p["state"] for p in state["pools"]} == {"a": "exhausted", "b": "available"}
    approval = state["approvals"][0]
    assert (approval["kind"], approval["objective_title"]) == ("accept", "Command line todo list")

    objective = api.get(f"/api/objectives/{objective_id}").json()
    task = objective["tasks"][0]
    assert {c["status"] for c in task["criteria"]} == {"passed"} and task["criteria_current"]
    assert objective["final_check"]["passed"]
    checks = [r["id"] for r in objective["runs"] if r["kind"] == "verify"]
    assert [tuple(objective["verdicts"][c].values()) for c in checks] == [(2, 5), (5, 5), (1, 1)]
    names = {r["id"]: r["agent_id"] for r in objective["runs"]}
    assert [(names[h["from_run_id"]], names[h["to_run_id"]]) for h in objective["handoffs"]] == [("alpha", "beta")]
    assert {u["agent_id"]: u["simulated"] for u in objective["usage"]}["beta"]  # never shown as real numbers
    assert api.get("/api/usage").json() == objective["usage"] and api.get("/api/usage?days=0").status_code == 422
    report = api.get(f"/api/objectives/{objective_id}/report")
    assert report.headers["content-type"].startswith("text/markdown") and "alpha → beta" in report.text
    detail = api.get(f"/api/tasks/{task['id']}").json()
    assert len(detail["runs"]) == 4 and len(detail["verifications"]) == 2
    handoff = api.get(f"/api/handoffs/{detail['handoffs'][1]['id']}").json()
    assert "[PASSES] **add**" in handoff["brief"] and handoff["to_agent"] == "beta"

    work = [r for r in detail["runs"] if r["kind"] == "work"]
    run = api.get(f"/api/runs/{work[1]['id']}").json()
    assert {c["agent_id"]: c["reason"] for c in run["candidates"]} == {"alpha": "quota", "beta": ""}
    assert (run["handoff"]["from_agent"], run["handoff"]["reason"]) == ("alpha", "quota_exhausted")
    events = api.get(f"/api/runs/{work[1]['id']}/events").json()
    assert events[-1]["kind"] == "final"
    assert api.get(f"/api/runs/{work[1]['id']}/events", params={"after": events[-2]["seq"]}).json() == events[-1:]
    assert '"kind": "final"' in api.get(f"/api/runs/{work[1]['id']}/log").text
    for kind, row in (("objective", objective_id), ("task", task["id"]), ("run", work[1]["id"])):
        files = {f["path"]: f for f in api.get(f"/api/diff/{kind}/{row}").json()["files"]}
        assert "+++ b/todo/store.py" in files["todo/store.py"]["diff"] and not files["todo/store.py"]["cut"]
    checkpoint = detail["checkpoints"][0]["id"]
    assert api.get(f"/api/diff/checkpoint/{checkpoint}").json()["files"]
    history = api.get("/api/events", params={"objective_id": objective_id, "limit": 500}).json()
    assert any("Передача: alpha → beta" in e["text"] for e in history)

    assert api.post(f"/api/approvals/{approval['id']}", json={"approve": True}).status_code == 200
    lab.until_objective(objective_id, "accepted")
    assert api.post(f"/api/approvals/{approval['id']}", json={"approve": True}).status_code == 409


def test_work_carried_to_a_chat_and_back(api, lab, user_repo):
    """The route for ChatGPT dots and Claude Duet: a bundle out, a zip file or a patch in."""
    api.post("/api/pools", json={"id": "chat", "provider": "openai", "label": "ChatGPT"})
    api.post("/api/agents", json={"id": "dots", "adapter": "manual", "pool_id": "chat"})
    lab.agent("beta", capabilities=["work"])
    project = lab.nexus.add_project(user_repo)
    task = {
        "key": "hi", "title": "Say hi", "agent": "dots", "checks": [{"id": "hi", "run": "grep -q hi hi.txt"}],
        "criteria": [{"id": "hi", "text": "hi.txt says hi", "check": "hi"}],
    }  # fmt: skip
    api.post(f"/api/projects/{project['id']}/objectives", json={"spec": {"title": "Hi", "tasks": [task]}})
    run = lab.run_until(lambda: next((r for r in lab.runs() if r["state"] == "running"), None))

    bundle = zipfile.ZipFile(io.BytesIO(api.get(f"/api/runs/{run['id']}/bundle").content))
    assert set(bundle.namelist()) == {"BRIEF.md", "project/README.md"}
    brief = bundle.read("BRIEF.md").decode()
    assert "hi.txt says hi" in brief and "PROGRESS.md" not in brief and "How to return" in brief

    # First answer: a zip file with the wrong content. NEXUS finds out by itself.
    answer = io.BytesIO()
    with zipfile.ZipFile(answer, "w") as archive:
        archive.writestr("project/hi.txt", "hello")
    body = {"summary": "Done", "archive_base64": base64.b64encode(answer.getvalue()).decode()}
    assert api.post(f"/api/runs/{run['id']}/submit", json=body).json()["changed"] == ["hi.txt"]
    again = lab.run_until(lambda: next((r for r in lab.runs() if r["seq"] == 2 and r["state"] == "running"), None))
    assert lab.task("hi")["failures"] == 1

    patch = "--- a/hi.txt\n+++ b/hi.txt\n@@ -1 +1 @@\n-hello\n\\ No newline at end of file\n+hi\n"
    refused = api.post(f"/api/runs/{again['id']}/submit", json={"summary": "x", "patch": patch.replace("hello", "bye")})
    assert refused.status_code == 400 and "Патч не подходит" in refused.json()["error"]["message"]
    assert api.post(f"/api/runs/{again['id']}/submit", json={"summary": "Fixed", "patch": patch}).status_code == 200
    lab.run_until(lambda: lab.approval("accept"))
    assert api.get(f"/api/runs/{again['id']}/bundle").status_code == 409


def test_memory_can_be_inspected_and_corrected(api, lab, user_repo):
    project = lab.nexus.add_project(user_repo)
    url = f"/api/projects/{project['id']}/memory"
    entry = api.post(url, json={"kind": "constraint", "text": "Only the standard library"}).json()
    assert api.post(url, json={"kind": "note", "text": "only the standard  library!"}).status_code == 409
    api.patch(f"/api/memory/{entry['id']}", json={"text": "Any library with an MIT licence"})
    api.patch(f"/api/memory/{entry['id']}", json={"status": "retired"})
    found = api.get(url).json()[0]
    assert (found["text"], found["status"]) == ("Any library with an MIT licence", "retired")


def test_private_agent_settings_are_not_shown(api, lab):
    api.post("/api/pools", json={"id": "p", "provider": "x", "label": "X"})
    settings = {"env": {"HTTPS_PROXY": "http://user:secret@proxy"}}
    answer = api.post("/api/agents", json={"id": "a", "adapter": "mock", "pool_id": "p", "config": settings})
    assert "secret" not in answer.text and "secret" not in api.get("/api/state").text
    # Because they are hidden, changing one setting has to leave the others alone.
    api.patch("/api/agents/a", json={"config": {"model": "big"}})
    assert lab.rows(db.agents)[0]["config"] == {**settings, "model": "big"}
    api.patch("/api/agents/a", json={"config": {"model": None}})
    assert lab.rows(db.agents)[0]["config"] == settings
    # ... and a key that would start to cost money is refused outright.
    paid = {"id": "b", "adapter": "claude-code", "pool_id": "p", "config": {"env": {"ANTHROPIC_API_KEY": "k"}}}
    refused = api.post("/api/agents", json=paid)
    assert refused.status_code == 400 and "платный API" in refused.json()["error"]["message"]


BAD = [
    ("patch", "/api/projects/{project}", {"settings": {"setup": ["\ud800"]}}),
    ("patch", "/api/projects/{project}", {"settings": {"setup": "make"}}),
    ("patch", "/api/projects/{project}", {"setup": ["make"]}),
    ("post", "/api/projects", {"path": "a\0b"}),
    ("post", "/api/projects", {"path": "x" * 5000}),
    ("post", "/api/projects", {"path": "~nobody-with-this-name/x"}),
    ("post", "/api/projects/{project}/objectives", {"spec": {"title": "x" * 300}}),
    ("post", "/api/projects/{project}/objectives", {"plan_yaml": "tasks: {"}),
    ("post", "/api/agents", {"id": "new", "adapter": "mock", "pool_id": "pool-solo", "config": {"env": 5}}),
    ("post", "/api/agents", {"id": "new", "adapter": "mock", "pool_id": "pool-solo", "config": {"env": {"A": 1}}}),
    ("post", "/api/agents", {"id": "new", "adapter": "mock", "pool_id": "pool-solo", "config": {"speed": 1}}),
    ("post", "/api/agents", {"id": "new", "adapter": "mock", "pool_id": "pool-solo", "max_parallel": 0}),
    ("patch", "/api/agents/solo", {"priority": 10**30}),
    ("patch", "/api/agents/solo", {"config": {"arguments": "-x"}}),
    ("post", "/api/pools/pool-solo/authorize", {}),
    ("post", "/api/pools/pool-solo/authorize", {"usd": "nan"}),
    ("post", "/api/runs/run_x/submit", {"summary": "x", "archive_base64": "привет"}),
    ("get", "/api/events?limit=0", None),
    ("get", "/api/events?after=99999999999999999999", None),
    ("get", "/api/events?objective_id=%00", None),
    ("get", "/api/runs/run_x/log?tail=-1", None),
    ("get", "/api/objectives/a%00b", None),
]


@pytest.mark.parametrize(("method", "path", "body"), BAD)
def test_nonsense_is_refused_and_leaves_no_trace(api, lab, user_repo, method, path, body):
    lab.agent("solo")
    project = lab.nexus.add_project(user_repo)["id"]
    before = [lab.rows(table) for table in (db.projects, db.agents, db.pools, db.objectives)]
    content = {} if body is None else {"content": json.dumps(body), "headers": {"content-type": "application/json"}}
    response = api.request(method, path.format(project=project), **content)
    assert 400 <= response.status_code < 500, response.text
    assert re.search("[а-я]", response.json()["error"]["message"]), response.text
    assert [lab.rows(table) for table in (db.projects, db.agents, db.pools, db.objectives)] == before
    assert api.get("/api/state").status_code == 200


def test_a_failure_inside_nexus_is_told_in_words(lab, monkeypatch):
    client = TestClient(create_app(lab.nexus), base_url="http://localhost:8787", raise_server_exceptions=False)
    client.headers["Authorization"] = f"Bearer {lab.config.token()}"

    def full_disk():
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(lab.store, "read", full_disk)
    failed = client.get("/api/state")
    assert failed.status_code == 500 and failed.json()["error"]["message"] == "на диске нет места"


def test_a_draft_that_no_check_covers_any_more_gets_a_review(api, lab, user_repo):
    lab.agent("solo")
    checked = {"key": "one", "title": "One", "checks": [{"id": "c", "run": "true"}]}
    spec = {
        "title": "One",
        "autonomy": "manual",
        "tasks": [{**checked, "criteria": [{"id": "c", "text": "x", "check": "c"}]}],
    }
    lab.nexus.create_objective(lab.nexus.add_project(user_repo)["id"], spec)
    task = lab.task("one")
    assert not task["review"]
    more = [*task["criteria"], {"id": "nice", "text": "It looks good"}]
    assert api.patch(f"/api/tasks/{task['id']}", json={"criteria": more}).json()["review"]
    assert not api.patch(f"/api/tasks/{task['id']}", json={"review": False}).json()["review"]  # the user decides


def test_the_output_of_a_run(api, lab, user_repo, monkeypatch):
    lab.agent("solo", recipe="files", files={"one": {"a.txt": "a"}})
    project = lab.nexus.add_project(user_repo, settings={"setup": ["echo " + "x" * 50 + "; exit 1"]})
    lab.nexus.create_objective(project["id"], {"title": "One", "tasks": [{"key": "one", "title": "One"}]})
    lab.run_until(lambda: lab.approval("blocked"))
    log = f"/api/runs/{lab.runs()[0]['id']}/log?stream="
    whole = api.get(f"{log}setup")
    assert (whole.text, whole.headers["x-full-size"]) == ("x" * 50 + "\n", "51")
    assert api.get(f"{log}setup&tail=11").text == "x" * 10 + "\n"
    assert api.get(f"{log}setup&tail=11&whole=true").text == whole.text
    assert api.get(f"{log}stdout").headers["x-full-size"] == "0"

    measure = Path.stat

    def print_more(self, **options):
        found = measure(self, **options)
        if self.name == "setup.log":
            with open(self, "a") as file:
                file.write("more")
        return found

    monkeypatch.setattr(Path, "stat", print_more)
    for part in ("whole=true", "tail=11"):
        answer = api.get(f"{log}setup&{part}")
        assert len(answer.content) == int(answer.headers["content-length"])


def test_tasks_can_be_taken_out_of_a_plan(api, lab, user_repo):
    lab.agent("solo", recipe="files")
    project = lab.nexus.add_project(user_repo)
    tasks = [{"key": k, "title": k, "depends_on": d} for k, d in (("a", []), ("b", ["a"]), ("c", []))]
    lab.nexus.create_objective(project["id"], {"title": "Plan", "autonomy": "manual", "tasks": tasks})
    asked = lambda: api.get("/api/approvals").json()[0]  # noqa: E731
    assert asked()["detail"]["tasks"] == 3
    assert api.post(f"/api/tasks/{lab.task('a')['id']}/cancel", json={}).status_code == 200
    assert asked()["detail"]["tasks"] == 1  # b cannot be done without a
    api.post(f"/api/tasks/{lab.task('c')['id']}/cancel", json={})
    answer = api.post(f"/api/approvals/{asked()['id']}", json={"approve": True})
    assert (answer.status_code, answer.json()["error"]["message"].split(".")[0]) == (409, "В плане не осталось задач")
    assert (asked()["state"], lab.objective(asked()["objective_id"])["state"]) == ("pending", "plan_review")


def test_the_branch_of_a_project(api, lab, user_repo):
    project = lab.nexus.add_project(user_repo)["id"]
    assert "нет ветки gone" in api.patch(f"/api/projects/{project}", json={"branch": "gone"}).json()["error"]["message"]
    run_git(user_repo, "branch", "next")
    changed = api.patch(f"/api/projects/{project}", json={"branch": "next", "settings": {"setup": ["make"]}}).json()
    assert (changed["default_branch"], changed["settings"]["setup"]) == ("next", ["make"])


# -- live updates -----------------------------------------------------------------------------------


def wait_until(done, timeout: float = 20) -> None:
    deadline = time.monotonic() + timeout
    while not done():
        assert time.monotonic() < deadline
        time.sleep(0.02)


@pytest.fixture
def live(lab):
    server = uvicorn.Server(uvicorn.Config(create_app(lab.nexus), port=0, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    with httpx.Client(
        base_url=f"http://127.0.0.1:{port}", headers={"Authorization": f"Bearer {lab.config.token()}"}, timeout=10
    ) as client:
        yield client
    server.should_exit = True
    server.force_exit = True
    thread.join(5)


@pytest.fixture
def engine(lab):
    stop = threading.Event()
    thread = threading.Thread(target=lab.engine.run_forever, args=(stop,))
    thread.start()
    yield
    stop.set()
    thread.join(10)


def test_stream_reports_changes_and_resumes(live, engine, lab, user_repo):
    lab.agent("solo", recipe="files", files={"one": {"a.txt": "a"}}, delay=0.3)
    project = lab.nexus.add_project(user_repo)
    seen: list[dict] = []
    with live.stream("GET", "/api/stream") as response:
        assert response.headers["content-type"].startswith("text/event-stream")
        lines = response.iter_lines()
        assert next(lines) == "retry: 2000"
        lab.nexus.create_objective(project["id"], {"title": "One", "tasks": [{"key": "one", "title": "One"}]})
        last_id = None
        for line in lines:
            if line.startswith("id: "):
                last_id = int(line[4:])
            if line.startswith("data: ") and len(line) > 8:
                seen.append(json.loads(line[6:]))
            if any(e["type"] == "run.finished" for m in seen for e in m["events"]):
                break
    kinds = [e["type"] for m in seen for e in m["events"]]
    assert kinds[0] == "objective.created" and "run.started" in kinds
    assert any(m["activity"] for m in seen)  # new output of a running agent, which is not an event of its own
    ids = [e["id"] for m in seen for e in m["events"]]
    assert ids == sorted(set(ids))

    wait_until(lambda: lab.approval("review"))
    lab.nexus.remember(project["id"], "note", "Written while nobody was listening")
    with live.stream("GET", "/api/stream", headers={"Last-Event-ID": str(last_id)}) as response:
        for line in response.iter_lines():
            if line.startswith("data: ") and len(line) > 8:
                first = json.loads(line[6:])["events"]
                break
    with lab.store.read() as tx:
        missed = [e["id"] for e in tx.find(db.events, db.events.c.id > last_id, order=db.events.c.id)]
    assert [e["id"] for e in first] == missed and first[-1]["type"] == "memory.added"


def test_stream_after_the_database_was_replaced(live, lab, user_repo):
    """The browser remembers a number from the earlier one. It would otherwise wait until that is reached again."""
    with live.stream("GET", "/api/stream", headers={"Last-Event-ID": "123456"}) as response:
        lines = response.iter_lines()
        assert next(lines) == "retry: 2000"
        lab.nexus.add_project(user_repo)
        told = next(json.loads(line[6:]) for line in lines if line.startswith("data: ") and len(line) > 8)
    assert [e["type"] for e in told["events"]] == ["project.added"]


def test_stream_ends_when_the_browser_leaves(live, lab, monkeypatch):
    """A closed tab must not leave a loop behind that reads the database forever."""
    reads: list[int] = []
    read = lab.store.read
    monkeypatch.setattr(lab.store, "read", lambda: reads.append(1) or read())
    monkeypatch.setattr(app_module, "STREAM_INTERVAL", 0.02)

    def quiet() -> bool:
        before = len(reads)
        time.sleep(0.3)
        return len(reads) == before

    with live.stream("GET", "/api/stream") as response:
        lines = response.iter_lines()  # kept, because dropping the iterator closes the connection
        assert next(lines) == "retry: 2000"
        wait_until(lambda: len(reads) > 5)
        assert not quiet()
    wait_until(quiet, timeout=5)


def test_responses_forbid_what_the_dashboard_does_not_need(api):
    for headers in (api.get("/api/state").headers, api.get("/").headers, api.get("/api/nothing").headers):
        assert headers["x-frame-options"] == "DENY" and headers["x-content-type-options"] == "nosniff"
        assert "frame-ancestors 'none'" in headers["content-security-policy"]
    assert api.get("/api/state").headers["cache-control"] == "no-store"


def test_the_browser_asks_for_the_pages_again_after_an_update(lab, tmp_path):
    for name in ("index.html", "_next/static/abc.js"):
        (tmp_path / "web" / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "web" / name).write_text("x")
    client = TestClient(create_app(lab.nexus, static=tmp_path / "web"), base_url="http://localhost:8787")
    assert client.get("/").headers["cache-control"] == "no-cache"
    assert "immutable" in client.get("/_next/static/abc.js").headers["cache-control"]


def test_orbit_project_scope_and_revocation(api, lab, user_repo):
    origin = "http://localhost:8000"
    path = "/orbit/v1/status"
    client = TestClient(create_app(lab.nexus), base_url="http://localhost:8787")
    assert client.get("/api/orbit").status_code == 401
    assert api.get("/api/orbit").json() == {"project_id": None}
    one = lab.nexus.add_project(user_repo)
    two = lab.nexus.add_project(user_repo.parent / "other", create=True)
    for project in (one, two):
        lab.nexus.create_objective(
            project["id"], {"title": project["name"], "description": "private", "tasks": [{"key": "a", "title": "A"}]}
        )
    issue = "/api/orbit/" + one["id"]
    assert client.post(issue, json={}).status_code == 401
    assert api.post(issue, json={}, headers={"origin": origin}).status_code == 403
    key = api.post(issue, json={}).json()["key"]
    assert key not in (lab.config.home / "orbit.access").read_text()
    assert api.get("/api/orbit").json() == {"project_id": one["id"]}
    assert client.options(path, headers={"Origin": origin, "Access-Control-Request-Method": "GET"}).status_code == 204
    assert client.get(path, headers={"origin": origin}).status_code == 403
    assert client.get(path, headers={"origin": origin, "X-Orbit-Key": lab.config.token()}).status_code == 403
    client.headers.update({"Origin": origin, "X-Orbit-Key": key})
    assert client.get("/api/state").status_code == 401
    assert client.get(path, headers={"Origin": "http://localhost:8001"}).status_code == 403
    result = client.get(path)
    assert result.headers["access-control-allow-origin"] == origin
    assert result.headers["cache-control"] == "no-store"
    assert [g["title"] for g in result.json()["goals"]] == [one["name"]]
    assert "private" not in result.text and str(user_repo) not in result.text
    assert result.json()["goals"][0]["total"] == 1
    newer = api.post("/api/orbit/" + two["id"], json={}).json()["key"]
    assert client.get(path).status_code == 403
    client.headers["X-Orbit-Key"] = newer
    assert client.get(path).json()["id"] == two["id"]
    assert api.request("DELETE", "/api/orbit", json={}).status_code == 200
    assert client.get(path).status_code == 403
