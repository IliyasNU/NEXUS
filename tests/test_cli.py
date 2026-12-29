"""The command line, used the way docs/guide.ru.md describes it."""

from __future__ import annotations

import re
import zipfile
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from conftest import run_git
from lab import Lab
from nexus import background, cli, config, db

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


def test_options_count_more_than_the_plan(nexus, lab, user_repo, tmp_path):
    plan = tmp_path / "plan.yaml"
    plan.write_text(PLAN)
    nexus("project", "add", user_repo, "--name", "hello")
    options = ("--autonomy", "manual", "--title", "Иначе", "--check", "test -f hi.txt", "--check", "true")
    created = nexus("submit", "hello", plan, *options)
    objective = lab.objective(number("obj", created))
    assert (objective["title"], objective["autonomy"], objective["state"]) == ("Иначе", "manual", "plan_review")
    assert [c["run"] for c in objective["checks"]] == ["grep -q hi hi.txt", "test -f hi.txt", "true"]
    assert lab.task("hello")["state"] == "draft"
    assert "Цель отменена" in nexus("reject", number("apr", nexus("approvals")))


def test_what_was_asked_for_waits_until_nexus_runs(nexus, lab, user_repo):
    """Commands only write to the database. Saying "done" while an agent goes on working would mislead."""
    lab.agent("slow", delay=30)
    lab.agent("other")
    nexus("project", "add", user_repo, "--name", "hello")
    spec = {"title": "One", "tasks": [{"key": "one", "title": "One"}]}
    objective = lab.nexus.create_objective(lab.rows(db.projects)[0]["id"], spec)
    [run] = lab.run_until(lambda: [r for r in lab.runs() if r["state"] == "running"])
    task = run["task_id"]
    for command in (("drill", run["id"]), ("reassign", task, "other"), ("pause", task), ("resume", task)):
        assert "До тех пор работающие агенты продолжают" in nexus(*command)
    assert "До тех пор" in nexus("cancel", objective["id"])
    assert "NEXUS не запущен" in nexus("pool", "available", "pool-slow")
    lab.run_until(lambda: lab.runs()[0]["state"] == "finished")


def test_mistakes_are_explained_in_one_line(nexus, lab, user_repo, tmp_path, monkeypatch):
    (tmp_path / "picture.png").write_bytes(b"\x89PNG\xff\xfe")
    nexus("project", "add", user_repo, "--name", "[/x]")  # nothing in a name is taken for markup
    assert "[/x]" in nexus("project", "list")
    lab.nexus.add_pool("chat", "openai", "Chat")
    lab.nexus.add_agent("dots", "manual", "chat", capabilities=["work"])
    spec = {"title": "One", "tasks": [{"key": "one", "title": "One", "agent": "dots"}]}
    objective = lab.nexus.create_objective(lab.rows(db.projects)[0]["id"], spec)
    [run] = lab.run_until(lambda: [r for r in lab.runs() if r["state"] == "running"])
    project = lab.rows(db.projects)[0]["id"]
    for command, said in (
        (("manual", "export", objective["id"]), "вне NEXUS"),
        (("manual", "submit", project, "-m", "x"), "вне NEXUS"),
        (("manual", "submit", run["id"], "-m", "x", "--zip", tmp_path / "no.zip"), "no.zip: нет такого файла"),
        (("manual", "submit", run["id"], "-m", "x", "--patch", tmp_path / "picture.png"), "не похож на текст"),
        (("submit", "[/x]", tmp_path / "picture.png"), "Не удалось прочитать"),
        (("report", objective["id"], "-o", tmp_path / "no" / "report.md"), "report.md: нет такого файла или каталога"),
        (("pool", "authorize", "chat", "nan"), "обычным числом"),
        (("demo", "--dir", tmp_path / "picture.png"), "это не каталог"),
    ):
        output = nexus(*command, code=1)
        assert said in output and output.count("\n") == 1, output
    # The number of the task leads to the same package as the number of the run.
    nexus("manual", "export", run["task_id"], "-o", tmp_path / "task.zip")
    assert zipfile.is_zipfile(tmp_path / "task.zip")

    monkeypatch.setenv("NEXUS_DATABASE_URL", "postgresql://nobody@127.0.0.1:1/nothing")
    assert "База данных недоступна" in nexus("status", code=1)


@pytest.mark.parametrize(
    ("line", "variables", "said"),
    [
        ("", {"NEXUS_PORT": "abc"}, "port: нужно номер порта от 1 до 65535, а указано abc"),
        ("port = 70000", {}, "port: нужно номер порта"),
        ("max_parallel_runs = 0", {}, "max_parallel_runs: нужно целое число больше нуля"),
        ("max_parallel_runs = true", {}, "нужно целое число больше нуля, а указано True"),
        ('idle_timeout = "900"', {}, "idle_timeout: нужно число секунд или 0"),
        ("run_timeout = -1", {}, "run_timeout: нужно число секунд или 0"),
        ('keep_logs_days = "90"', {}, "keep_logs_days: нужно число дней или 0"),
        ("keep_workspaces = 1", {}, "keep_workspaces: нужно true или false"),
        ("", {"NEXUS_KEEP_WORKSPACES": "maybe"}, "keep_workspaces: нужно true или false"),
        ('isolation = "docker"', {}, "isolation: auto, bwrap или none"),
        ("speed = 1", {}, "Неизвестные настройки"),
        ("port = ", {}, "ошибка в формате TOML"),
        ("# \xff", {}, "ошибка в формате TOML"),
    ],
)
def test_settings_are_checked(nexus, lab, monkeypatch, line, variables, said):
    (lab.config.home / "nexus.toml").write_text(line, encoding="latin-1")
    for name, value in variables.items():
        monkeypatch.setenv(name, value)
    assert said in nexus("link", code=1)


def test_settings_from_every_place(lab, monkeypatch):
    (lab.config.home / "nexus.toml").write_text("port = 9000\nrun_timeout = 60\nkeep_workspaces = true\n")
    monkeypatch.setenv("NEXUS_PORT", "9001")
    monkeypatch.setenv("NEXUS_KEEP_WORKSPACES", "no")
    monkeypatch.setenv("NEXUS_HOST", "")  # as good as not set
    monkeypatch.setenv("NEXUS_IDLE_TIMEOUT", "0")  # without a limit
    found = config.load(lab.config.home, tick_interval=1)
    assert (found.port, found.run_timeout, found.keep_workspaces, found.host) == (9001, 60, False, "127.0.0.1")
    assert found.idle_timeout == 0


def test_agents_and_projects_can_be_changed_and_removed(nexus, lab, user_repo, tmp_path):
    lab.agent("solo", recipe="files", files={"hello": {"hi.txt": "hi\n"}})
    shown = nexus("agent", "set", "solo", "--model", "big", "--priority", 7, "--role", "work", "--role", "python")
    assert "solo" in shown
    [agent] = lab.rows(db.agents)
    assert (agent["config"]["model"], agent["priority"], agent["capabilities"]) == ("big", 7, ["work", "python"])
    nexus("agent", "set", "solo", "--model", "")
    assert "model" not in lab.rows(db.agents)[0]["config"] and "behaviour" in lab.rows(db.agents)[0]["config"]
    nexus("project", "add", user_repo, "--name", "hello")
    assert "shop" in nexus("project", "set", "hello", "--name", "shop", "--path", user_repo.rename(tmp_path / "moved"))
    plan = tmp_path / "plan.yaml"
    plan.write_text(PLAN)
    objective = number("obj", nexus("submit", "shop", plan))
    lab.until_objective(objective, "acceptance")

    nexus("export", objective, tmp_path / "try")
    assert (tmp_path / "try" / "hi.txt").read_text() == "hi\n"
    assert "уже что-то есть" in nexus("export", objective, tmp_path / "try", code=1)
    assert "незавершённые цели" in nexus("project", "remove", "shop", "--yes", code=1)
    nexus("cancel", objective)
    assert "moved" in nexus("project", "remove", "shop", "--yes")
    assert "Убран" in nexus("agent", "remove", "solo") and "Убран" in nexus("pool", "remove", "pool-solo")
    assert "пока пусто" in nexus("agent", "list") and "пока пусто" in nexus("project", "list")


def test_the_settings_of_a_project(nexus, user_repo):
    nexus("project", "add", user_repo, "--name", "hello", "--setup", "npm ci")
    run_git(user_repo, "branch", "next")
    assert "Подготовка: npm ci" in nexus("project", "set", "hello")
    changed = nexus("project", "set", "hello", "--branch", "next", "--setup", "make", "--setup", "make data")
    assert "ветка next" in changed and "Подготовка: make; make data" in changed
    assert "Подготовка" not in nexus("project", "set", "hello", "--setup", "")
    assert "нет ветки gone" in nexus("project", "set", "hello", "--branch", "gone", code=1)


def test_doctor_tells_what_is_missing(nexus, monkeypatch, tmp_path):
    monkeypatch.setenv("NEXUS_ISOLATION", "none")
    monkeypatch.setenv("PATH", str(tmp_path))
    output = " ".join(nexus("doctor", code=1).split())
    assert "✗ git 2.38 или новее не найден" in output
    assert "! Изоляция агентов выключена в настройках" in output and "! NEXUS не запущен nexus start" in output
    assert "! Claude Code не установлен" in output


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
    assert "не установлен: программа codex" in " ".join(nexus("agent", "list").split())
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


def test_manual_export_explains_when_run_is_still_being_prepared(nexus, lab, user_repo, tmp_path):
    nexus("pool", "add", "chat", "openai", "--title", "ChatGPT")
    nexus("agent", "add", "dots", "manual", "chat", "--role", "work")
    nexus("project", "add", user_repo, "--name", "hello")
    plan = tmp_path / "plan.yaml"
    plan.write_text(PLAN + "    agent: dots\n")
    nexus("submit", "hello", plan)
    lab.engine.tick()
    run = lab.run_until(lambda: next((r for r in lab.runs() if r["executor"] == "external"), None))
    with lab.store.write() as tx:
        tx.update(db.runs, run["id"], state="created")
    output = nexus("manual", "export", run["id"], "-o", tmp_path / "early.zip", code=1)
    assert "Задание ещё готовится" in output
    assert "никто не выполняет вне NEXUS" not in output


@pytest.mark.parametrize(
    ("command", "said"),
    [
        ("bogus", "нет команды «bogus»"),
        ("statu", "нет команды «statu». Возможно, 'status'"),
        ("events --folow", "нет параметра --folow. Похожие: --follow"),
        ("submit", "не указано: PROJECT"),
        ("manual submit x", "не указан параметр --message"),
        ("serve --port", "после --port нужно значение"),
        ("serve --port abc", "--port: нужно целое число"),
        ("autostart maybe", "on|off: «maybe» не подходит, допустимо: 'on', 'off'"),
        ("approve a b", "лишние слова: b"),
        ("demo --agent codex", "нужны хотя бы два агента"),
        ("pool authorize p abc", "usd: нужно число"),
        ("agent set a --parallel 0", "--parallel: должно быть не меньше 1"),
        ("agent set a --parallel 33", "--parallel: должно быть не больше 32"),
        ("agent add a manual p --parallel 0", "--parallel: должно быть не меньше 1"),
        ("autostart", "не указано: on|off, допустимо: on, off"),
        ("project add /tmp --new=yes", "параметр --new не принимает значение"),
    ],
)
def test_the_command_line_explains_itself_in_russian(nexus, command, said):
    output = nexus(*command.split(), code=2)
    assert f"Ошибка: {said}" in output, output
    assert "Input should" not in output and "Choose from" not in output


def test_cli_edge_cases_for_paths_interrupts_and_quoting(nexus, lab, user_repo, monkeypatch):
    # Invalid ~user path must produce a one-line Russian error instead of a RuntimeError traceback.
    output = nexus("submit", "~nonexistent_user_xyz/app", "--title", "x", code=1)
    assert "Нет проекта с номером" in output and "RuntimeError" not in output

    # project_add quotes names with spaces and escapes Rich markup in the auto-detected setup hint.
    (user_repo / "package-lock.json").write_text("{}")
    run_git(user_repo, "add", "-A")
    run_git(user_repo, "commit", "-qm", "lock")
    added = nexus("project", "add", user_repo, "--name", "my [red]app")
    assert "'my [red]app'" in added

    # project_by_name resolves Windows-style paths via linux_path.
    monkeypatch.setattr(
        cli, "linux_path", lambda given: user_repo if str(given).startswith("C:\\") else cli.Path(given)
    )
    with lab.store.read() as tx:
        assert cli.project_by_name(tx, r"C:\work\user-repo")["name"] == "my [red]app"

    # KeyboardInterrupt returns exit code 130 without a traceback.
    def boom(*_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.Commands, "invoke", boom)
    result = CliRunner().invoke(cli.app, ["link"])
    assert result.exit_code == 130


def test_what_agents_will_not_see_is_said_before(nexus, lab, user_repo, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".gitconfig").write_text(f"[core]\n\texcludesFile = {tmp_path}/ignored\n")
    (tmp_path / "ignored").write_text(".idea\n")
    (user_repo / ".idea").write_text("what the user ignores everywhere")
    (user_repo / "README.md").unlink()
    run_git(user_repo, "-c", "core.autocrlf=true", "checkout", "--", "README.md")  # as Git for Windows does it
    assert (user_repo / "README.md").read_bytes() == b"# Sample\r\n"
    (user_repo / "draft.py").write_text("x")
    assert "Незакоммиченных изменений: 1." in nexus("project", "add", user_repo)
    index = (user_repo / ".git" / "index").stat().st_mtime_ns
    assert "Незакоммиченных изменений: 1." in nexus("submit", "user-repo", "--title", "Something")
    assert (user_repo / ".git" / "index").stat().st_mtime_ns == index
    run_git(user_repo, "add", "-A")
    run_git(user_repo, "commit", "-qm", "draft")
    assert "Незакоммиченных" not in nexus("submit", "user-repo", "--title", "Something else")
    (tmp_path / "code").mkdir()
    (tmp_path / "code" / "app.py").write_text("x")
    for wish in ((), ("--new",)):
        assert "git init" in nexus("project", "add", tmp_path / "code", *wish, code=1)


def test_a_result_of_an_older_run_names_the_new_one(nexus, lab, user_repo):
    lab.nexus.add_pool("chat", "openai", "Chat")
    lab.nexus.add_agent("dots", "manual", "chat", capabilities=["work"])
    checks = [{"id": "there", "run": "test -f x"}]
    spec = {"title": "One", "tasks": [{"key": "one", "title": "One", "agent": "dots", "checks": checks}]}
    lab.nexus.create_objective(lab.nexus.add_project(user_repo)["id"], spec)
    open_run = lambda n: lambda: len(lab.runs()) == n and lab.runs()[-1]["state"] == "running"  # noqa: E731
    lab.run_until(open_run(1))
    nexus("manual", "submit", lab.runs()[0]["id"], "-m", "half", "--unfinished")
    lab.run_until(open_run(2))
    first, second = lab.runs()
    assert first["error"] is None and first["summary"] == "half"
    assert second["id"] in nexus("manual", "submit", first["id"], "-m", "again", code=1)


def test_the_drive_of_windows_fills_up_first(tmp_path, monkeypatch):
    """In WSL, Linux sees a terabyte that is a file on a drive with much less."""
    sizes = {tmp_path: 1000, tmp_path / "c": 7}
    (tmp_path / "c").mkdir()
    monkeypatch.setattr(background, "WINDOWS_DRIVE", tmp_path / "c")
    monkeypatch.setattr("shutil.disk_usage", lambda place: SimpleNamespace(free=sizes[place]))
    here = config.load(tmp_path)
    monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
    assert background.free_space(here) == 1000
    monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu-24.04")
    assert background.free_space(here) == 7
