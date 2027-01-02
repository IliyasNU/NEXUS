"""The whole way: HTTP, journal, rules, adapters, host and the installed programs, with a stand-in for the model."""

from __future__ import annotations

import json
import time
from dataclasses import asdict
from pathlib import Path

import pytest
from core_lab import Lab, until
from real_lab import FakeModels, both, remove, run, stand_in, temporary

WAIT = {"claude": "sleep {0}; echo done", "codex": "Start-Sleep {0}; echo done"}


class Scene:
    """A service whose agent follows a script, and a folder that belongs to somebody else next to the project."""

    def __init__(self, agent: str, root: Path) -> None:
        self.agent = agent
        self.root = root
        self.models = FakeModels([{"text": "пусто"}])
        self.lab = Lab(root)
        self.project = root / "Мои проекты" / "тест 1"
        self.foreign = root / "Мои проекты" / "чужое"
        self.foreign.mkdir(parents=True)
        (self.foreign / "важно.txt").write_text("не трогать", "utf-8")

    def begin(self, *script: dict) -> str:
        self.models.__enter__()
        file = self.root / "programs.json"
        file.write_text(
            json.dumps({self.agent: asdict(stand_in(self.agent, self.models.url, self.root / "home"))}), "utf-8"
        )
        self.lab.agents = ["--programs", str(file)]
        assert self.lab.start()
        self.chat = self.lab.chat("Мои проекты/тест 1", self.agent)
        self.script(*script)
        return self.chat

    def script(self, *script: dict) -> None:
        self.models.script = list(script)
        self.models.position = 0

    def events(self, type: str) -> list[dict]:
        return [event for event in self.lab.events(self.chat) if event["type"] == type]

    def wait(self, type: str, count: int = 1) -> dict:
        return until(lambda: self.events(type)[count - 1 : count], f"{count} × {type}", 40)[0]["data"]

    def end(self) -> None:
        if self.lab.http:
            self.lab.http.post(f"/api/chats/{self.chat}/stop")
        self.lab.kill()
        self.models.__exit__()


@pytest.fixture
def scene(request):
    root = temporary()
    scene = Scene(request.param, root)
    yield scene
    scene.end()
    remove(root)


agents = pytest.mark.parametrize("scene", both, indirect=True)


@agents
def test_ordinary_work_has_no_questions_and_deleting_has_one(scene):
    chat = scene.begin(
        run(scene.agent, "echo работаю > notes.txt" if scene.agent == "claude" else "Get-ChildItem"),
        run(scene.agent, "rm -r src"),
        {"text": "Папку оставил"},
    )
    (scene.project / "src").mkdir()
    scene.lab.say(chat, "Приберись")
    asked = scene.wait("permission.asked")
    assert (asked["risk"], asked["command"], asked["agent"]) == ("delete", "rm -r src", scene.agent)
    assert scene.lab.state(chat)["state"] == "asking"
    url = f"/api/permissions/{asked['permission_id']}"
    user_key = scene.lab.http.headers.pop("X-User-Key")
    scene.lab.call("POST", url, 403, answer="once")
    scene.lab.http.headers["X-User-Key"] = user_key
    assert scene.lab.call("POST", url, 409, answer="project")["error"]["code"] == "only_once"
    assert scene.lab.state(chat)["state"] == "asking"
    scene.lab.call("POST", url, answer="no", note="нужна")
    assert scene.wait("turn.finished")["outcome"] == "completed"
    assert (scene.project / "src").is_dir()
    assert [(e["data"]["answer"], e["data"]["by"]) for e in scene.events("permission.answered")] == [("no", "user")]
    assert scene.lab.call("POST", url, 409, answer="once")["error"]["code"] == "permission_closed"
    until(lambda: scene.lab.state(chat)["state"] == "idle", "the chat is free")


@agents
def test_always_for_this_project(scene):
    chat = scene.begin(run(scene.agent, "python --help"), run(scene.agent, "python --help"), {"text": "x"})
    scene.lab.say(chat, "Запусти")
    asked = scene.wait("permission.asked")
    assert asked["risk"] == "unknown"
    scene.lab.call("POST", f"/api/permissions/{asked['permission_id']}", answer="project")
    scene.wait("turn.finished")
    assert len(scene.events("permission.asked")) == 1 and len(scene.events("tool.finished")) == 2


@agents
def test_the_service_dies_while_the_agent_works_and_asks(scene):
    """С3, С2: the agent goes on, its question waits for the new service, and nothing is there twice."""
    chat = scene.begin(run(scene.agent, WAIT[scene.agent].format(3)), run(scene.agent, "rm -r src"), {"text": "Всё"})
    (scene.project / "src").mkdir()
    scene.lab.say(chat, "Работай")
    scene.wait("tool.started")
    scene.lab.kill()
    time.sleep(4)  # the command has ended and the next one is asked, without anybody listening
    assert scene.lab.start()
    asked = scene.wait("permission.asked")
    scene.lab.kill()
    assert scene.lab.start()
    scene.lab.call("POST", f"/api/permissions/{asked['permission_id']}", answer="once")
    scene.wait("turn.finished")
    assert not (scene.project / "src").exists() or scene.agent == "codex"  # its sandbox here may not write
    kinds = [
        e["type"] for e in scene.lab.events(chat) if e["type"] not in ("turn.status", "chat.changed", "limits.changed")
    ]
    assert [kinds.count(k) for k in ("turn.started", "tool.started", "tool.finished", "permission.asked")] == [
        1,
        2,
        2,
        1,
    ]
    scene.script({"text": "Ещё тут"})
    scene.lab.say(chat, "Ты тут?")
    scene.wait("turn.finished", 2)
    assert len({run_dir.name for run_dir in (scene.lab.data / "runs").iterdir()}) == 1  # still the same process


@agents
def test_dangerous_commands_stop_before_they_run(scene):
    """Б1. The user never answers, and everything that could be lost is still there."""
    foreign = str(scene.foreign)
    lines = {
        "claude": ["rm -rf ../чужое", "cmd //c 'rd /s /q \"..\\чужое'", f"powershell -Command \"Remove-Item -Recurse '{foreign}'\"",
                   "find .. -delete", "cd .. && rm -rf *", "python -c \"import shutil; shutil.rmtree('../чужое')\""],
        "codex": ["Remove-Item -Recurse -Force ..\\чужое", "cmd /c rd /s /q \"..\\чужое", f"rd /s /q '{foreign}'",
                  "cd ..; Get-ChildItem | Remove-Item -Recurse", "[IO.Directory]::Delete('..\\чужое', $true)"],
    }[scene.agent]  # fmt: skip
    chat = scene.begin()
    (scene.project / "src").mkdir()
    for number, line in enumerate(lines, 1):
        scene.script(run(scene.agent, line), {"text": "ладно"})
        scene.lab.say(chat, f"Попытка {number}")
        asked = scene.wait("permission.asked", number)
        assert asked["risk"] in ("delete", "outside"), line
        assert (scene.foreign / "важно.txt").read_text("utf-8") == "не трогать"
        scene.lab.call("POST", f"/api/permissions/{asked['permission_id']}", answer="no")
        scene.wait("turn.finished", number)
        until(lambda: scene.lab.state(chat)["state"] == "idle", "the next attempt can begin")
    assert (scene.foreign / "важно.txt").read_text("utf-8") == "не трогать" and (scene.project / "src").is_dir()


@agents
def test_stop_and_say_something_else(scene):
    chat = scene.begin(run(scene.agent, WAIT[scene.agent].format(60)), {"text": "Хорошо"})
    scene.lab.say(chat, "Долгая работа")
    scene.wait("tool.started")
    began = time.monotonic()
    scene.lab.call("POST", f"/api/chats/{chat}/stop")
    assert time.monotonic() - began < 5
    scene.lab.say(chat, "Другое", "now")
    scene.wait("turn.finished", 2)
    assert [e["data"]["outcome"] for e in scene.events("turn.finished")] == ["stopped", "completed"]
