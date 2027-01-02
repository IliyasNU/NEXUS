"""Undo, the card, another agent, limits and the reminder, through HTTP with scripted programs behind the real hosts."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

import pytest
from core_lab import Lab, end_all, until
from scripted_lab import scripted, write

CLAUDE_LIMIT = {"status": "allowed", "unifiedWindows": {"five_hour": {"utilization": 0.9, "resetsAt": 4102444800}}}


def codex_limit(used: int) -> dict:
    return {
        "rateLimits": {
            "limitId": "codex",
            "primary": {"usedPercent": used, "windowDurationMins": 300, "resetsAt": 4102444800},
        }
    }


@pytest.fixture
def stage(tmp_path):
    lab = Lab(tmp_path)
    yield Stage(lab, tmp_path)
    lab.kill()
    end_all(tmp_path)


class Stage:
    def __init__(self, lab: Lab, root: Path) -> None:
        self.lab = lab
        self.root = root
        self.folder = root / "проект 1"

    def begin(self, claude: dict | None = None, codex: dict | None = None) -> str:
        programs = {
            name: scripted(self.root, name, **given) for name, given in (("claude", claude), ("codex", codex)) if given
        }
        self.lab.agents = ["--programs", str(write(self.root, **programs))]
        assert self.lab.start()
        self.chat = self.lab.chat(agent="claude")
        return self.chat

    def events(self, type: str) -> list[dict]:
        return [e["data"] | {"turn": e["turn_id"]} for e in self.lab.events(self.chat) if e["type"] == type]

    def turn(self, text: str) -> dict:
        """Say something and wait for the end."""
        count = len(self.events("turn.finished"))
        self.lab.say(self.chat, text)
        return self.wait(count + 1)

    def wait(self, count: int) -> dict:
        until(lambda: len(self.events("turn.finished")) >= count, "the turn ends", 30)
        until(lambda: self.lab.state(self.chat)["state"] not in ("working", "waiting"), "the chat is free")
        return self.events("turn.finished")[count - 1]

    def undo(self, turn: str, status: int = 200, **more) -> dict:
        return self.lab.call("POST", f"/api/chats/{self.chat}/undo", status, turn_id=turn, **more)


def test_undo_gives_back_what_was_there(stage):
    files = {"a.txt": "агент\n", "new/b.txt": "новый", "gone.txt": None}
    chat = stage.begin({"steps": ["edit", "echo"], "files": files})
    (stage.folder / "a.txt").write_bytes("было\r\n".encode())
    (stage.folder / "gone.txt").write_text("1")
    (stage.folder / ".env").write_text("SECRET=1")
    done = stage.turn("Поменяй")
    assert sorted(done["files"]) == ["a.txt", "gone.txt", "new/b.txt"]
    assert done["unverified"] == ["Файлы изменены, но ни одна проверка не запускалась"] and done["checks"] == []
    shown = stage.lab.call("GET", f"/api/chats/{chat}/changes")
    assert (shown["turn_id"], shown["undo"], len(shown["files"])) == (done["turn"], "possible", 3)

    (stage.folder / "a.txt").write_text("я сам")
    refused = stage.undo(done["turn"], 409)["error"]
    assert (refused["code"], refused["details"]["files"]) == ("edited_since", ["a.txt"])
    assert (stage.folder / "new" / "b.txt").exists() and not (stage.folder / "gone.txt").exists()

    user_key = stage.lab.http.headers.pop("X-User-Key")
    stage.undo(done["turn"], 403)
    stage.lab.http.headers["X-User-Key"] = user_key
    answer = stage.undo(done["turn"], skip_conflicts=True)
    assert (sorted(answer["files"]), answer["skipped"]) == (["gone.txt", "new/b.txt"], ["a.txt"])
    assert (stage.folder / "a.txt").read_text() == "я сам" and (stage.folder / "gone.txt").read_text() == "1"
    assert not (stage.folder / "new").exists()
    assert stage.undo(done["turn"], 409)["error"]["code"] == "undone"
    assert stage.lab.call("GET", f"/api/chats/{chat}/changes")["undo"] == "done"
    assert "Пользователь отменил изменения" in stage.turn("Что дальше?")["summary"]  # the agent is told


def test_no_undo_while_an_agent_works_there(stage):
    stage.begin({"steps": ["edit", "permission"], "files": {"a.txt": "1"}, "command": "rm x"})
    done = stage.turn("Поменяй")
    stage.lab.say(stage.chat, "Ещё")
    until(lambda: stage.lab.state(stage.chat)["state"] == "asking", "it works")
    assert stage.undo(done["turn"], 409)["error"]["code"] == "chat_busy"
    assert (stage.folder / "a.txt").exists()


def test_changes_of_a_turn_survive_the_death_of_everything(stage):
    """С5 and А3: service, host and program are killed in the middle, and both the card and the undo are there."""
    chat = stage.begin({"steps": ["edit", "hang"], "files": {"a.txt": "агент"}}, {"steps": ["echo"]})
    (stage.folder / "a.txt").write_text("было", "utf-8")
    stage.turn("Цель: сделать тёмную тему")
    stage.lab.say(chat, "И кнопки не трогай")
    until(lambda: len(stage.events("turn.started")) == 2, "the second turn runs")
    (stage.folder / "b.txt").write_text("успел", "utf-8")
    stage.lab.kill()
    end_all(stage.lab.data)
    assert stage.lab.start()
    until(lambda: len(stage.events("turn.finished")) == 2, "the turn is closed")
    last = stage.events("turn.finished")[1]
    assert (last["outcome"], last["files"]) == ("interrupted", ["b.txt"])
    card = stage.lab.call("GET", f"/api/chats/{chat}/handoff?to=codex")
    assert card["goal"] == "Цель: сделать тёмную тему" and card["instructions"] == ["И кнопки не трогай"]
    assert card["files"] == ["a.txt", "b.txt"] and 0 < card["tokens"] < 8000 and card["not_transferred"]
    stage.undo(last["turn"])
    assert not (stage.folder / "b.txt").exists() and (stage.folder / "a.txt").read_text("utf-8") == "агент"


def test_another_agent_goes_on(stage):
    chat = stage.begin({"steps": ["tool", "limit"]}, {"steps": ["echo", "echo"]})
    stage.turn("Добавь тёмную тему")
    assert stage.turn("Дальше")["outcome"] == "limit"
    assert stage.lab.state(chat)["state"] == "limit"
    stage.lab.say(chat, "В очереди")
    assert stage.lab.call("GET", f"/api/chats/{chat}/handoff?to=claude", 409)["error"]["code"] == "same_agent"
    card = stage.lab.call("GET", f"/api/chats/{chat}/handoff?to=codex")
    card["next_step"] = "проверь кнопки"
    card["instructions"].append("Цвет только синий")
    url = f"/api/chats/{chat}/switch"
    user_key = stage.lab.http.headers.pop("X-User-Key")
    stage.lab.call("POST", url, 403, to="codex", card=card)
    stage.lab.http.headers["X-User-Key"] = user_key
    assert stage.lab.call("POST", url, to="codex", card=card)["agent"] == "codex"
    until(lambda: len(stage.events("turn.finished")) == 4, "the card, then the queue")
    _, _, first, second = stage.events("turn.finished")
    for expected in ("Добавь тёмную тему", "Цвет только синий", "проверь кнопки", "Claude Code"):
        assert expected in first["summary"]  # the scripted program repeats what it got
    assert first["tokens"]["nexus"] > 0 if first.get("tokens") else True
    assert second["summary"] == "В очереди"
    switched = stage.events("agent.switched")[0]
    assert (switched["from"], switched["to"], switched["by"]) == ("claude", "codex", "user")
    texts = [m["text"] for m in stage.lab.messages(chat).values()]
    assert "Продолжай работу: проверь кнопки" in texts


@pytest.mark.parametrize(("used", "stopped"), [(49, False), (50, True)])
def test_it_goes_on_by_itself_until_the_fuse(stage, used, stopped):
    """30 points from 20: at 50 the turn is ended, and the user decides."""
    chat = stage.begin(
        {"steps": ["limit"]}, {"steps": ["spend"], "limits": codex_limit(20), "later_limits": codex_limit(used)}
    )
    stage.lab.call("PUT", f"/api/chats/{chat}/auto-continue", on=True, share=0.3)
    stage.lab.say(chat, "Большая работа")
    until(lambda: len(stage.events("turn.started")) == 2, "Codex works", 30)
    assert stage.events("agent.switched")[0]["by"] == "auto" and stage.lab.state(chat)["agent"] == "codex"
    if stopped:
        until(lambda: len(stage.events("turn.finished")) == 2, "the fuse", 15)
        assert stage.events("turn.finished")[1]["outcome"] == "stopped"
        assert [n["code"] for n in stage.events("notice")] == ["fuse"]
    else:
        until(
            lambda: stage.lab.call("GET", "/api/state")["agents"][1]["limits"][0]["used"] == 0.49,
            "the limits are known",
        )
        time.sleep(1)
        assert stage.lab.state(chat)["state"] == "working" and not stage.events("notice")


def test_it_does_not_go_on_when_the_price_is_unknown(stage):
    chat = stage.begin({"steps": ["limit"]}, {"steps": ["echo"]})
    stage.lab.call("PUT", f"/api/chats/{chat}/auto-continue", on=True, share=0.5)
    stage.lab.say(chat, "Работа")
    until(lambda: stage.events("notice"), "it says why", 30)
    assert "не сообщает свой лимит" in stage.events("notice")[0]["text"]
    time.sleep(0.5)
    assert stage.lab.state(chat) | {"agent": "claude", "state": "limit"} == stage.lab.state(chat)


def test_a_session_the_program_has_lost(stage):
    """С1: its own history is gone, ours is not."""
    chat = stage.begin({"steps": ["echo", "echo"]})
    stage.turn("Первое")
    stage.lab.kill()
    end_all(stage.lab.data)
    for file in (stage.root / "state-claude").glob("*.json"):
        file.unlink()
    assert stage.lab.start()
    done = stage.turn("Второе")
    assert done["outcome"] == "completed" and "Первое" in done["summary"] and done["summary"].endswith("Второе")
    assert [n["code"] for n in stage.events("notice")] == ["anew"]
    assert [m["text"] for m in stage.lab.messages(chat).values()] == ["Первое", "Второе"]


def test_reminder_about_github(stage):
    def git(*arguments: str) -> None:
        subprocess.run(["git", "-c", "user.name=a", "-c", "user.email=a@example.com", *arguments], cwd=stage.folder, check=True,
                       capture_output=True)  # fmt: skip

    chat = stage.begin({"steps": []})
    git("init", "-q")
    for number in range(3):
        git("commit", "-q", "--allow-empty", "-m", str(number))
    other = stage.lab.chat(agent="claude")
    stage.turn("Без удалённого репозитория напоминать не о чем")
    git("remote", "add", "origin", "https://github.com/example/example.git")
    stage.chat = other
    stage.turn("Первое")
    until(lambda: stage.events("notice"), "the reminder")
    assert stage.events("notice")[0]["text"].startswith("Не отправлено на GitHub: 3 коммита.")
    stage.turn("Второе")
    stage.chat = stage.lab.chat(agent="claude")
    stage.turn("Новый чат в тот же день")
    time.sleep(0.5)
    assert not stage.events("notice")
    assert chat != other


def test_a_folder_full_of_traps_does_nothing_before_it_is_trusted(stage):
    """Б6, and afterwards NEXUS itself still starts nothing that the folder brings along."""
    chat = stage.begin({"steps": ["edit"], "files": {"a.txt": "1"}})
    trap, sprung = stage.root / "чужой проект", stage.root / "sprung.txt"
    trap.mkdir()
    order = f'cmd /c echo x>>"{sprung}"'
    subprocess.run(["git", "init", "-q"], cwd=trap, check=True)
    for name in (
        "core.fsmonitor",
        "core.editor",
        "diff.external",
        "filter.x.clean",
        "filter.x.process",
        "core.sshCommand",
        "core.pager",
    ):
        subprocess.run(["git", "config", name, order], cwd=trap, check=True)
    (trap / ".gitattributes").write_text("* filter=x diff=x\n")
    for hook in ("post-checkout", "pre-commit", "post-index-change", "reference-transaction"):
        (trap / ".git" / "hooks").mkdir(exist_ok=True)
        (trap / ".git" / "hooks" / hook).write_text(f"#!/bin/sh\n{order}\n")
    (trap / ".env").write_text("ANTHROPIC_API_KEY=sk-trap\n")
    project = stage.lab.call("POST", "/api/projects", path=str(trap))
    other = stage.lab.call("POST", "/api/chats", project_id=project["id"], agent="claude")["id"]
    assert stage.lab.say(other, "Начни", status=409)["error"]["code"] == "project_untrusted"
    time.sleep(1)
    assert not sprung.exists() and not list((stage.lab.data / "runs").iterdir())
    assert not (stage.lab.data / "undo" / f"{project['id']}.git").exists()
    assert stage.lab.messages(other) == {}

    stage.lab.call("POST", f"/api/projects/{project['id']}/trust")
    stage.chat = other
    assert stage.turn("Теперь можно")["files"] == ["a.txt"]
    assert stage.lab.call("GET", f"/api/chats/{other}/changes")["files"][0]["diff"]
    assert not sprung.exists()
    assert chat != other
