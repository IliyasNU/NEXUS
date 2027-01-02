"""Who gets in, and who gets the keys."""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import httpx
import pytest
from core_lab import ROOT, Lab, spawn


def test_without_the_key_or_from_elsewhere(lab: Lab, tmp_path: Path) -> None:
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "index.html").write_text("<!doctype html>окно", encoding="utf-8")
    assert lab.start("--web", str(tmp_path / "web"))
    base = f"http://127.0.0.1:{lab.hello['port']}"
    good = {"Authorization": f"Bearer {lab.hello['key']}"}

    def get(path: str = "/api/state", **headers: str) -> int:
        return httpx.get(base + path, headers=headers, trust_env=False).status_code

    assert get(**good) == 200
    assert get() == 401
    assert get(Authorization="Bearer nope") == 401
    assert get(Authorization=f"Bearer {lab.hello['user_key']}") == 401
    assert get(**good, Host="evil.example") == 421
    assert get(**good, Host=f"localhost:{lab.hello['port']}") == 421
    assert get(**good, Origin="https://evil.example") == 403
    assert get(**good, Origin="null") == 403
    assert get(**good, Origin=base) == 200
    assert get("/api/nothing", **good) == 404
    assert get("/docs") == 404
    page = httpx.get(base, trust_env=False)
    assert page.status_code == 200 and "script-src 'self'" in page.headers["Content-Security-Policy"]
    form = httpx.post(
        base + "/api/projects",
        content='{"path": "C:/"}',
        headers={**good, "Content-Type": "text/plain"},
        trust_env=False,
    )
    assert form.status_code == 415


def test_what_only_the_user_may_do(lab: Lab) -> None:
    assert lab.start() and lab.http
    chat = lab.chat()
    project = lab.state(chat)["project_id"]
    for given in (None, lab.hello["key"]):
        headers = {"X-User-Key": given or ""}
        for method, path, body in (
            ("POST", f"/api/projects/{project}/trust", None),
            ("PUT", f"/api/chats/{chat}/auto-continue", {"on": True, "share": 1}),
            ("PATCH", "/api/settings", {"theme": "dark"}),
        ):
            answer = lab.http.request(method, path, headers=headers, json=body)
            assert (answer.status_code, answer.json()["error"]["code"]) == (403, "user_key_required"), path
    assert lab.state(chat)["auto_continue"]["on"] is False


def test_the_keys_are_written_nowhere(lab: Lab) -> None:
    assert lab.start()
    chat = lab.chat()
    lab.say(chat, "привет")
    lab.kill()
    for file in lab.data.rglob("*"):
        if file.is_file():
            content = file.read_bytes()
            assert lab.hello["key"].encode() not in content and lab.hello["user_key"].encode() not in content, file


def test_a_second_start_hands_over_the_keys(lab: Lab) -> None:
    assert lab.start()
    for _ in range(3):
        second = spawn(lab.data, "--fake")
        assert json.loads(second.communicate(timeout=20)[0]) == lab.hello
        assert second.returncode == 0
    lab.kill()
    old = lab.hello
    assert lab.start()
    assert lab.hello["user_key"] != old["user_key"]


def test_two_starts_at_the_same_moment(lab: Lab) -> None:
    both = [spawn(lab.data, "--fake") for _ in range(3)]
    try:
        lines = [json.loads(p.stdout.readline()) for p in both if p.stdout]
        assert lines[0] == lines[1] == lines[2] and "port" in lines[0]
    finally:
        for process in both:
            process.kill()


AGENT = """
import subprocess, sys, win32api, win32job
job = win32job.CreateJobObject(None, r"Local\\NEXUS2-agent-test")
win32job.AssignProcessToJobObject(job, win32api.GetCurrentProcess())
done = subprocess.run(sys.argv[1:], capture_output=True, timeout=30)
sys.stdout.buffer.write(done.stdout)
"""


@pytest.mark.parametrize("running", [True, False])
def test_an_agent_does_not_get_the_keys(lab: Lab, running: bool) -> None:
    """Б4: an agent, or what it has started, runs the service to learn the keys."""
    if running:
        assert lab.start()
    lab.data.mkdir(exist_ok=True)
    command = [sys.executable, "-m", "nexus2.core", "--parent-window", "--data", str(lab.data), "--fake"]
    got = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(AGENT), *command], cwd=ROOT, capture_output=True, timeout=60
    )
    answer: dict[str, Any] = json.loads(got.stdout)
    assert answer["error"]["code"] == "agent_asks", got
    if running:  # and the user still gets them
        assert json.loads(spawn(lab.data, "--fake").communicate(timeout=20)[0]) == lab.hello


def test_an_agent_cannot_ask_the_pipe_itself(lab: Lab) -> None:
    assert lab.start()
    script = f"""
import win32api, win32file, win32job
job = win32job.CreateJobObject(None, r"Local\\NEXUS2-agent-pipe")
win32job.AssignProcessToJobObject(job, win32api.GetCurrentProcess())
from pathlib import Path
from nexus2.core.keys import pipe_name
pipe = win32file.CreateFile(pipe_name(Path({str(lab.data)!r})), 0xC0000000, 0, None, 3, 0, None)
import sys
sys.stdout.buffer.write(win32file.ReadFile(pipe, 4096)[1])
"""
    got = subprocess.run([sys.executable, "-c", script], cwd=ROOT, capture_output=True, timeout=30)
    assert json.loads(got.stdout)["error"]["code"] == "agent_asks", got


def test_a_key_for_paid_use_is_told_about_once(lab: Lab) -> None:
    """Л2: the user gets to know it, without the key itself, and not at every start."""
    for _ in range(2):
        assert lab.start(ANTHROPIC_API_KEY="sk-paid-1")
        lab.kill()
    assert lab.start(ANTHROPIC_API_KEY="sk-paid-1")
    with lab.stream(0) as events:
        chat = lab.chat()
        found = []
        for event in events:
            found.append(event)
            if event["type"] == "chat.changed" and event["chat_id"] == chat:
                break
    told = [e["data"] for e in found if e["type"] == "notice"]
    assert (
        [n["code"] for n in told] == ["api_key"]
        and "ANTHROPIC_API_KEY" in told[0]["text"]
        and "sk-paid" not in str(found)
    )
