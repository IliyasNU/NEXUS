"""The command line, used the way docs/guide.ru.md describes it."""

from __future__ import annotations

import re
import zipfile

import pytest
from typer.testing import CliRunner

from conftest import run_git
from lab import Lab
from nexus import cli, db

PLAN = """
title: Приветствие в терминале
checks:
  - {id: all, run: grep -q hi hi.txt}
tasks:
  - key: hello
    title: Файл с приветствием
    criteria: [{id: hi, text: В файле есть hi, check: hi}]
    checks: [{id: hi, run: grep -q hi hi.txt}]
"""


@pytest.fixture
def lab(tmp_path, database_url):
    return Lab(tmp_path / "home", database_url)


@pytest.fixture
def nexus(lab, database_url, monkeypatch):
    monkeypatch.setenv("NEXUS_HOME", str(lab.config.home))
    monkeypatch.setenv("NEXUS_DATABASE_URL", database_url)
    monkeypatch.setattr(cli.console, "width", 100)

    def nexus(*args: object, code: int = 0) -> str:
        result = CliRunner().invoke(cli.app, [str(a) for a in args])
        assert result.exit_code == code, result.output
        return result.output

    return nexus


def number(kind: str, output: str) -> str:
    """The first number of this kind, which has to be on one line to be of any use."""
    found = re.search(rf"\b{kind}_[0-9a-z]{{10}}\b", output)
    assert found, output
    return found[0]


def test_from_the_first_project_to_the_accepted_branch(nexus, lab, user_repo, tmp_path):
    plan = tmp_path / "план.yaml"
    plan.write_text(PLAN)
    assert "hello" in nexus("project", "add", user_repo, "--name", "hello")
    assert "hello" in nexus("project", "list")
    nexus("memory", "add", "hello", "Только стандартная библиотека", "--kind", "constraint")
    entry = number("mem", nexus("memory", "list", "hello"))
    nexus("memory", "edit", entry, "Python 3.12")
    assert "вы" in (kept := nexus("memory", "list", "hello")) and "Python 3.12" in kept
    nexus("memory", "retire", entry)
    assert "пока пусто" in nexus("memory", "list", "hello")

    lab.agent("solo", recipe="files", files={"hello": {"hi.txt": "hi\n"}})
    created = nexus("submit", "hello", plan)
    assert "в работе" in created and "NEXUS не запущен" in created
    objective = number("obj", created)
    lab.until_objective(objective, "acceptance")

    status = nexus("status")
    assert objective in status and "1 из 1" in status and "Принять результат" in status
    run = number("run", nexus("status", objective[:9]))
    assert "Файл с приветствием" in nexus("brief", run)
    assert "+hi" in nexus("diff", objective) and "+hi" in nexus("diff", run)
    assert "Цель создана" in nexus("events")
    nexus("report", objective, "-o", tmp_path / "report.md")
    assert "grep -q hi hi.txt" in (tmp_path / "report.md").read_text()

    approval = number("apr", nexus("approvals"))
    assert "Ошибка" in nexus("reject", approval, code=1)  # what should be different?
    assert "согласовано" in nexus("approve", approval)
    lab.until_objective(objective, "accepted")
    assert run_git(user_repo, "show", "nexus/privetstvie-v-terminale:hi.txt") == "hi\n"


def test_steering_the_work(nexus, lab, user_repo):
    lab.agent("slow", delay=30)
    lab.agent("other", recipe="files", files={"check-me": {}}, capabilities=["review"])
    nexus("project", "add", user_repo, "--name", "hello")
    objective = number("obj", nexus("submit", "hello", "--title", "Что-то сделать", "--check", "true"))
    lab.run_until(lambda: lab.objective(objective)["state"] != "planning" or lab.runs("plan"))
    nexus("pause", objective)
    assert "на паузе" in nexus("status")
    nexus("resume", objective)
    nexus("cancel", objective)
    lab.until_objective(objective, "cancelled")
    assert "NotFound" not in nexus("status", "obj_nothing", code=1)
    assert "Ошибка" in nexus("diff", "nonsense", code=1)
    assert "Ошибка" in nexus("submit", "nobody", "--title", "x", code=1)


def test_agents_resources_and_work_done_by_hand(nexus, lab, user_repo, tmp_path):
    nexus("pool", "add", "chat", "openai", "--title", "ChatGPT")
    nexus("agent", "add", "dots", "manual", "chat", "--role", "work")
    nexus("agent", "disable", "dots")
    assert "выключен" in nexus("agent", "list")
    nexus("agent", "enable", "dots")
    nexus("agent", "add", "missing", "codex", "chat", "--role", "review")
    with lab.store.write() as tx:
        tx.update(
            db.agents, "missing", health="unavailable", health_detail="not_installed: codex was not found in PATH"
        )
    assert "не установлен: codex" in nexus("agent", "list")
    nexus("pool", "add", "paid", "openai", "--billing", "api")
    nexus("pool", "authorize", "paid", "2.5")
    nexus("pool", "available", "chat")
    assert "$0.00 из $2.50" in nexus("pool", "list")

    nexus("project", "add", user_repo, "--name", "hello")
    plan = tmp_path / "plan.yaml"
    plan.write_text(PLAN + "    agent: dots\n")
    objective = number("obj", nexus("submit", "hello", plan))
    waiting = lab.run_until(lambda: next((r for r in lab.runs() if r["state"] == "running"), None))
    nexus("manual", "export", waiting["id"], "-o", tmp_path / "task.zip")
    assert "BRIEF.md" in zipfile.ZipFile(tmp_path / "task.zip").namelist()
    (tmp_path / "answer.patch").write_text("--- /dev/null\n+++ b/hi.txt\n@@ -0,0 +1 @@\n+hi\n")
    nexus("manual", "submit", waiting["id"], "--patch", tmp_path / "answer.patch", "-m", "Готово")
    lab.until_objective(objective, "acceptance")
    assert "Ошибка" in nexus("manual", "export", waiting["id"], code=1)
    assert lab.rows(db.agents)[0]["enabled"]
