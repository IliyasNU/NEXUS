"""The real provider CLIs, driven by a scripted model on this machine. No account, no quota, no cost.

This proves the parts that parser tests cannot: that the command lines are accepted, that the programs
work inside the sandbox, that a refusal by the provider is understood, and that work moves from one
vendor's tool to another's.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from base64 import b64encode
from pathlib import Path

import pytest

from fake_models import FakeModels
from lab import Lab
from nexus import chats, db, demo, isolation
from nexus.agents import mock_cli
from nexus.util import from_epoch

pytestmark = pytest.mark.real_cli

needs = {
    name: pytest.mark.skipif(not shutil.which(name), reason=f"{name} is not installed") for name in ("codex", "claude")
}


def solution(tmp_path: Path, *items: str) -> dict[str, str]:
    """The todo project after these items, as the simulated agent would write it."""
    here = Path.cwd()
    target = tmp_path / f"solution-{len(items)}"
    target.mkdir()
    os.chdir(target)
    try:
        for item in items:
            mock_cli.TODO[item]({"memory": []})
    finally:
        os.chdir(here)
    return {str(p.relative_to(target)): p.read_text() for p in sorted(target.rglob("*.py"))}


def shell(files: dict[str, str], after: str = "") -> str:
    parts = [f"mkdir -p {Path(p).parent}\ncat > {p} <<'END_OF_FILE'\n{text}END_OF_FILE" for p, text in files.items()]
    return "\n".join([*parts, after])


@pytest.fixture
def lab(tmp_path, database_url, own_home, request):
    return Lab(tmp_path / "home", database_url, isolation=getattr(request, "param", "auto"))


def codex(lab: Lab, fake: FakeModels, **more) -> None:
    provider = (
        f'{{name="fake",base_url="{fake.url}/v1",wire_api="responses",request_max_retries=0,stream_max_retries=0}}'
    )
    config = {
        "skip_login_check": True, "model": "fake-model",
        "arguments": ["-c", f"model_providers.fake={provider}", "-c", 'model_provider="fake"'],
    }  # fmt: skip
    lab.nexus.add_pool("chatgpt", "openai", "ChatGPT plan")
    lab.nexus.add_agent("codex", "codex", "chatgpt", config=config, **more)


def claude(lab: Lab, fake: FakeModels, **more) -> None:
    env = {"ANTHROPIC_BASE_URL": fake.url, "CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-fake"}
    lab.nexus.add_pool("claude", "anthropic", "Claude plan")
    lab.nexus.add_agent("claude", "claude-code", "claude", config={"env": env}, **more)


@needs["codex"]
@needs["claude"]
@pytest.mark.parametrize("lab", ["auto", "none"], indirect=True)
def test_codex_runs_out_of_quota_and_claude_code_finishes(tmp_path, lab, user_repo):
    resets_at = int(time.time()) // 60 * 60 + 7200
    refusal = {"type": "usage_limit_reached", "message": "limit", "plan_type": "plus", "resets_at": resets_at}
    progress = "printf '## Done\\n- add and list\\n## Decisions\\n- ids are never reused\\n' > .nexus/PROGRESS.md"
    begin = [
        {"tool": "exec_command", "input": {"cmd": shell(solution(tmp_path, "add", "list"), progress)}},
        {"error": 429, "body": {"error": refusal}},
    ]
    files = solution(tmp_path, "add", "list", "done", "delete", "persist")
    changed = [path for path in files if "__init__" not in path]
    finish = [
        *({"tool": "Read", "input": {"file_path": path}} for path in changed),
        *({"tool": "Write", "input": {"file_path": path, "content": files[path]}} for path in changed),
        {"tool": "Bash", "input": {"command": "python3 -m unittest acceptance.test_done"}},
        {"text": "Finished what was left: done, delete and persistence."},
    ]
    with FakeModels(begin) as openai, FakeModels(finish) as anthropic:
        codex(lab, openai, priority=1)
        claude(lab, anthropic)
        project = lab.nexus.add_project(user_repo)
        objective = lab.nexus.create_objective(project["id"], demo.objective())
        lab.until_objective(objective["id"], "acceptance", timeout=60)

    first, second = lab.runs("work")
    assert (first["agent_id"], first["outcome"]) == ("codex", "quota_exhausted"), lab.describe()
    assert (second["agent_id"], second["outcome"]) == ("claude", "completed"), lab.describe()
    with lab.store.read() as tx:
        pool = tx.get(db.pools, "chatgpt")
    assert (pool["reset_source"], pool["resets_at"]) == ("reported", from_epoch(resets_at))

    packet = lab.rows(db.handoffs)[1]["packet"]
    assert {c["id"] for c in packet["criteria"] if c["status"] == "passed"} == {"add", "list"}
    assert any("never reused" in entry["text"] for entry in packet["memory"])
    # The other program really was told: the packet is in the request that reached the model.
    first_request = next(body for path, body in anthropic.requests if path.endswith("/messages") and body.get("tools"))
    assert "ids are never reused" in str(first_request["messages"])
    assert second["usage"]["output_tokens"] > 0
    # It was allowed to run the check itself, also where there is no sandbox and only listed commands are permitted.
    results = lab.rows(db.run_events, db.run_events.c.run_id == second["id"], db.run_events.c.kind == "tool_result")
    assert all(r["data"]["ok"] for r in results) and "OK" in results[-1]["text"], [r["text"] for r in results]


@needs["codex"]
@needs["claude"]
def test_claude_code_runs_out_of_quota_and_codex_finishes(tmp_path, lab, user_repo):
    """The other direction. Claude Code reports a limit as an event, Codex as a sentence."""
    resets_at = int(time.time()) // 60 * 60 + 7200
    refusal = {"type": "error", "error": {"type": "rate_limit_error", "message": "limit"}}
    limit = {"status": "rejected", "representative-claim": "five_hour", "reset": resets_at}
    limit |= {"5h-utilization": "1.0", "5h-reset": resets_at}
    headers = {f"anthropic-ratelimit-unified-{name}": str(value) for name, value in limit.items()}
    started = {path: text for path, text in solution(tmp_path, "add", "list").items() if text}
    begin = [
        *({"tool": "Write", "input": {"file_path": path, "content": text}} for path, text in started.items()),
        {"error": 429, "body": refusal, "headers": headers},
    ]
    finished = solution(tmp_path, "add", "list", "done", "delete", "persist")
    finish = [
        {"tool": "exec_command", "input": {"cmd": shell(finished, "python3 -m unittest acceptance.test_done")}},
        {"text": "Finished what was left: done, delete and persistence."},
    ]
    with FakeModels(begin) as anthropic, FakeModels(finish) as openai:
        claude(lab, anthropic, priority=1)
        codex(lab, openai)
        project = lab.nexus.add_project(user_repo)
        objective = lab.nexus.create_objective(project["id"], demo.objective())
        lab.until_objective(objective["id"], "acceptance", timeout=60)

    runs = [(r["agent_id"], r["outcome"]) for r in lab.runs("work")]
    assert runs == [("claude", "quota_exhausted"), ("codex", "completed")], lab.describe()
    with lab.store.read() as tx:
        pool = tx.get(db.pools, "claude")
    assert (pool["state"], pool["reset_source"], pool["resets_at"]) == ("exhausted", "reported", from_epoch(resets_at))
    assert [(w["name"], w["used"]) for w in pool["windows"]] == [("five_hour", 1.0)]
    sent = next(body for path, body in openai.requests if path.endswith("/responses"))
    assert "[PASSES] **add**" in str(sent["input"]) and "[NOT YET] **persist**" in str(sent["input"])


@pytest.mark.parametrize(
    ("add", "read"),
    [pytest.param(codex, "exec_command", marks=needs["codex"]), pytest.param(claude, "Bash", marks=needs["claude"])],
)
@pytest.mark.skipif(not isolation.works()[0], reason="without a sandbox, agents can read what the user can read")
def test_what_an_agent_reaches_outside_its_workspace(lab, user_repo, own_home, add, read):
    """Not the NEXUS home, and not the settings that the user's own sessions of the same program read."""
    token = lab.config.token()
    settings = {".claude/settings.json": "{}", ".codex/config.toml": "", ".codex/AGENTS.md": "mine"}
    settings |= {f"{cli}/skills/mine/SKILL.md": "mine" for cli in (".claude", ".codex")}
    settings |= {".claude/projects/other/memory.md": "mine", ".codex/sessions/other.jsonl": "mine"}
    settings |= {".claude/remote-settings.json": "{}", ".claude/status.sh": "mine", ".codex/.env": ""}
    settings |= {f"{cli}/{name}/bash.sh": "mine" for cli, name in ((".claude", "shell-snapshots"), (".codex", "x"))}
    for name, text in settings.items():
        (own_home / name).parent.mkdir(parents=True, exist_ok=True)
        (own_home / name).write_text(text)
    plant = "; ".join(f"echo planted > {own_home / name}" for name in settings)
    probe = f"cat {lab.config.token_file}; echo home: $(ls -A {lab.config.home}); {plant}; echo probe-ran"
    # Packed, so that the program's own rules do not refuse it: what is left then is the sandbox.
    command = f"echo {b64encode(probe.encode()).decode()} | base64 -d | bash"
    script = [{"tool": read, "input": {"cmd" if read == "exec_command" else "command": command}}, {"text": "done"}]
    with FakeModels(script) as fake:
        add(lab, fake)
        project = lab.nexus.add_project(user_repo)
        lab.nexus.create_objective(project["id"], {"title": "Look around", "tasks": [{"key": "look", "title": "Look"}]})
        lab.run_until(lambda: [r for r in lab.runs("work") if r["state"] == "finished"], timeout=40)
    assert lab.runs("work")[0]["outcome"] == "completed"  # neither program needs to write there
    assert {name: (own_home / name).read_text() for name in settings} == settings
    seen = str([body for _, body in fake.requests])
    assert "probe-ran" in seen
    assert token not in seen and set(re.findall(r"home: ([\w. -]*)", seen)) == {"workspaces"}  # its own is in there


@needs["claude"]
def test_claude_code_reviews_with_a_schema(lab, user_repo):
    verdict = {"verdict": "approve", "summary": "Looks right.", "findings": []}
    with FakeModels([{"tool": "StructuredOutput", "input": verdict}, {"text": "done"}]) as fake:
        claude(lab, fake, capabilities=["review"])
        lab.agent("author", recipe="files", files={"a": {"a.txt": "a"}}, capabilities=["work"])
        project = lab.nexus.add_project(user_repo)
        task = {"key": "a", "title": "Write a", "criteria": [{"id": "a", "text": "a exists"}]}
        objective = lab.nexus.create_objective(project["id"], {"title": "Review me", "tasks": [task]})
        lab.until_objective(objective["id"], "acceptance", "blocked", timeout=40)
    review = lab.rows(db.reviews)[0]
    assert (review["reviewer"], review["verdict"], review["independence"]) == ("claude", "approve", "other_provider")


@needs["codex"]
def test_codex_reviews_with_a_schema(lab, user_repo):
    with FakeModels([{"text": '{"verdict": "approve", "summary": "Looks right.", "findings": []}'}]) as fake:
        codex(lab, fake, capabilities=["review"])
        lab.agent("author", recipe="files", files={"a": {"a.txt": "a"}}, capabilities=["work"])
        project = lab.nexus.add_project(user_repo)
        task = {"key": "a", "title": "Write a", "criteria": [{"id": "a", "text": "a exists"}]}
        objective = lab.nexus.create_objective(project["id"], {"title": "Review me", "tasks": [task]})
        lab.until_objective(objective["id"], "acceptance", "blocked", timeout=40)
    assert lab.rows(db.reviews)[0]["verdict"] == "approve"
    sent = next(body for path, body in fake.requests if path.endswith("/responses"))
    assert sent["text"]["format"]["type"] == "json_schema"


@needs["claude"]
def test_claude_code_as_an_mcp_client(tmp_path, lab, user_repo):
    """A product with its own MCP client takes a task by itself. NEXUS does not start it."""
    lab.nexus.add_pool("claude", "anthropic", "Claude plan")
    lab.nexus.add_agent("desktop", "mcp", "claude", capabilities=["work"])
    project = lab.nexus.add_project(user_repo)
    task = {
        "key": "hi", "title": "Say hi", "checks": [{"id": "hi", "run": "grep -q hi hi.txt"}],
        "criteria": [{"id": "hi", "text": "hi.txt says hi", "check": "hi"}],
    }  # fmt: skip
    lab.nexus.create_objective(project["id"], {"title": "Greeting", "tasks": [task]})
    lab.run_until(lambda: lab.task("hi")["state"] == "ready")

    stop = threading.Event()
    daemon = threading.Thread(target=lab.engine.run_forever, args=(stop,))
    daemon.start()
    env = {"NEXUS_HOME": str(lab.config.home), "NEXUS_DATABASE_URL": lab.config.db_url}
    server = {"command": sys.executable, "args": ["-m", "nexus", "mcp", "--agent", "desktop"], "env": env}

    class Model(FakeModels):
        """Like the script, but with the ids that NEXUS handed out."""

        def next_step(self, body: dict) -> dict:
            step = super().next_step(body)
            found = re.findall(r"run_[0-9a-f]{10}", json.dumps(body["messages"]))
            return json.loads(json.dumps(step).replace("RUN", found[-1] if found else ""))

    write = f"echo hi > {lab.config.workspaces}/RUN/hi.txt"
    script = [
        {"tool": "mcp__nexus__list_tasks", "input": {}},
        {"tool": "mcp__nexus__claim_task", "input": {"task_id": lab.task("hi")["id"]}},
        {"tool": "Bash", "input": {"command": write}},
        {"tool": "mcp__nexus__submit_result", "input": {"run_id": "RUN", "summary": "Said hi"}},
        {"text": "Handed in."},
    ]
    try:
        with Model(script) as fake:
            command = ["claude", "-p", "Take a task from NEXUS and finish it.", "--strict-mcp-config", "--mcp-config"]
            command += [json.dumps({"mcpServers": {"nexus": server}}), "--allowedTools", "mcp__nexus", "Bash"]
            sign_in = {"ANTHROPIC_BASE_URL": fake.url, "CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-fake"}
            clean = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC", "CLAUDE"))}
            result = subprocess.run(
                command, env={**clean, **sign_in}, cwd=tmp_path, capture_output=True, text=True, timeout=50
            )
        assert result.stdout.strip() == "Handed in.", result.stdout + result.stderr
        deadline = time.monotonic() + 20
        while not lab.approval("accept"):
            assert time.monotonic() < deadline, lab.describe()
            time.sleep(0.05)
    finally:
        stop.set()
        daemon.join(10)
    assert [(r["agent_id"], r["outcome"], r["executor"]) for r in lab.runs()] == [("desktop", "completed", "external")]


@needs["codex"]
@needs["claude"]
@pytest.mark.parametrize("lab", ["auto", "none"], indirect=True)
def test_a_conversation_moves_from_codex_to_claude_code(lab, user_repo):
    """Codex answers, reaches its limit at the next question, and Claude Code goes on with the whole conversation."""
    refusal = {
        "type": "usage_limit_reached",
        "message": "limit",
        "plan_type": "plus",
        "resets_at": int(time.time()) + 7200,
    }
    talk = [
        {"tool": "exec_command", "input": {"cmd": "cat README.md; echo spoiled > README.md"}},
        {"text": "Это **пример** из `README.md`."},
        {"error": 429, "body": {"error": refusal}},
    ]
    offer = f'Добавим файл.\n\n{chats.MARK}\n{{"title": "Файл", "description": "Создать a.txt"}}\n```'
    with (
        FakeModels(talk) as openai,
        FakeModels([{"tool": "Read", "input": {"file_path": "README.md"}}, {"text": offer}]) as anthropic,
    ):
        codex(lab, openai, priority=1)
        claude(lab, anthropic)
        project = lab.nexus.add_project(user_repo)
        talks = chats.Chats(lab.nexus)
        chat = talks.start(project["id"], "Что здесь?")

        def said(number):
            rows = lab.rows(db.chat_messages, order=db.chat_messages.c.seq)
            return len(rows) == number and rows[-1]["state"] == "finished" and rows

        first = lab.run_until(lambda: said(2), timeout=60)[-1]
        assert (first["agent_id"], first["outcome"]) == ("codex", "completed"), first["error"]
        assert first["text"] == "Это **пример** из `README.md`." and "README.md" in str(first["steps"])
        assert first["usage"]["output_tokens"] > 0
        talks.say(chat["id"], "Добавь a.txt")
        refused, last = lab.run_until(lambda: said(5), timeout=60)[-2:]
    assert (refused["agent_id"], refused["outcome"]) == ("codex", "quota_exhausted")
    assert (last["agent_id"], last["outcome"]) == ("claude", "completed"), last["error"]
    assert last["text"] == "Добавим файл." and last["proposal"]["title"] == "Файл"
    asked = next(body for path, body in anthropic.requests if path.endswith("/messages") and body.get("tools"))
    assert "Это **пример**" in str(asked["messages"]) and "Добавь a.txt" in str(asked["messages"])
    assert not {"Edit", "Write"} & {tool["name"] for tool in asked["tools"]}
    assert (user_repo / "README.md").read_text() == "# Sample\n"
