"""`nexus demo`, the way a user runs it."""

from __future__ import annotations

import io
import os
import subprocess
import sys
from pathlib import Path

import pytest
from rich.console import Console

from conftest import run_git
from fake_models import FakeModels
from nexus import config, db
from nexus.demo.scenario import Scenario
from nexus.service import Nexus
from test_contracts import needs, shell, solution


def rows(root: Path, table):
    with Nexus(config.load(root / "home")).store.read() as tx:
        return tx.find(table, order=table.c.created_at)


def test_demo_tells_the_whole_story(tmp_path):
    root = tmp_path / "demo"
    command = [sys.executable, "-m", "nexus", "demo", "--dir", str(root)]
    result = subprocess.run(command, capture_output=True, text=True, timeout=100, env={**os.environ, "COLUMNS": "160"})
    assert result.returncode == 0, result.stdout + result.stderr
    for part in ("SIGKILL", "alpha → beta — исчерпан лимит", "done: не выполнен", "Состояние цели: принята"):
        assert part in result.stdout, result.stdout
    assert "Запуски агентов" in result.stdout and "Traceback" not in result.stderr
    report = (root / "report.md").read_text()
    assert "| todo | alpha | beta | исчерпан лимит |" in report
    assert "✓ add, ✓ list, ✗ done, ✗ delete, ✗ persist" in report and "✓ persist" in report
    evidence = (root / "evidence.md").read_text()
    assert "| work | alpha | quota_exhausted |" in evidence and "| 2 of 5 |" in evidence and "Linux" in evidence
    assert str(tmp_path) not in evidence and "add passed, list passed, done failed" in evidence
    # The result is a branch of the sample project, and nothing else in it has changed.
    repo = root / "todo-project"
    assert run_git(repo, "status", "--porcelain") == "" and run_git(repo, "branch", "--show-current") == "main\n"
    assert "todo/store.py" in run_git(repo, "ls-tree", "-r", "--name-only", "nexus/command-line-todo-list")


def test_demo_stops_when_it_needs_help(tmp_path, monkeypatch):
    """Nobody is there to answer. Waiting until the time is over would look like a hang."""
    out = io.StringIO()
    scenario = Scenario(Console(file=out, width=160), tmp_path / "demo", [], {})
    monkeypatch.setattr(scenario, "_interrupt_and_restart", lambda deadline: None)
    add_agents = scenario._add_agents

    def idle_agents() -> None:
        add_agents()
        for name in ("alpha", "beta"):
            scenario.nexus.update_agent(name, config={"behaviour": {"recipe": "files", "files": {}}})

    monkeypatch.setattr(scenario, "_add_agents", idle_agents)
    assert not scenario.run(timeout=60)
    assert "Состояние цели: в работе" in out.getvalue() and "ничего не изменили" in out.getvalue()


@pytest.mark.real_cli
@needs["codex"]
@needs["claude"]
def test_demo_with_the_real_programs(tmp_path, own_home):
    """Codex is cut off in the middle of a command, Claude Code finishes. The models are scripted, the rest is real."""
    begin = [
        {"tool": "exec_command", "input": {"cmd": shell(solution(tmp_path, "add", "list"), "sleep 60")}},
        {"text": "This is never reached."},
    ]
    files = solution(tmp_path, "add", "list", "done", "delete", "persist")
    changed = [path for path in files if "__init__" not in path]
    finish = [
        *({"tool": "Read", "input": {"file_path": path}} for path in changed),
        *({"tool": "Write", "input": {"file_path": path, "content": files[path]}} for path in changed),
        {"text": "Finished."},
    ]
    out = io.StringIO()
    root = tmp_path / "demo"
    with FakeModels(begin) as openai, FakeModels(finish) as anthropic:
        provider = f'{{name="fake",base_url="{openai.url}/v1",wire_api="responses",request_max_retries=0}}'
        arguments = ["-c", f"model_providers.fake={provider}", "-c", 'model_provider="fake"']
        settings = {
            "codex": {"skip_login_check": True, "model": "fake-model", "arguments": arguments},
            "claude-code": {
                "env": {"ANTHROPIC_BASE_URL": anthropic.url, "CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-fake"}
            },
        }
        console = Console(file=out, width=160)
        ok = Scenario(console, root, ["codex", "claude-code"], settings).run(timeout=90)
    assert ok, out.getvalue() + (root / "daemon.log").read_text()
    work = [(r["agent_id"], r["outcome"]) for r in rows(root, db.runs) if r["kind"] == "work"]
    assert work == [("codex", "quota_exhausted"), ("claude-code", "completed")]
    assert "Обрываем агента codex" in out.getvalue()


def test_solo_success_is_not_a_handoff(tmp_path, monkeypatch):
    root = tmp_path / "solo"
    out = io.StringIO()
    scenario = Scenario(Console(file=out, width=160), root, [], {})
    register = scenario._add_agents

    def solo():
        register()
        scenario.nexus.update_agent("alpha", config={"behaviour": {}})

    monkeypatch.setattr(scenario, "_add_agents", solo)
    assert not scenario.run(timeout=60)
    with scenario.nexus.store.read() as tx:
        objective = tx.get(db.objectives, scenario.objective["id"])
    assert objective["state"] == "acceptance" and not objective["published_branch"]
    assert "brief.md" not in out.getvalue() and not (root / "brief.md").exists()
    assert "unconfirmed" in (root / "evidence.md").read_text()


def test_demo_ignores_the_service_database(tmp_path, monkeypatch):
    external = tmp_path / "service.db"
    monkeypatch.setenv("NEXUS_DATABASE_URL", f"sqlite:///{external}")
    root = tmp_path / "isolated"
    assert Scenario(Console(file=io.StringIO()), root, [], {}).run(timeout=60)
    assert not external.exists()
    assert (root / "home/nexus.db").exists()


def test_demo_does_not_overwrite_existing_state(tmp_path):
    from nexus.util import NexusError

    config_file = tmp_path / "home/nexus.toml"
    config_file.parent.mkdir()
    config_file.write_text("port = 8901")
    with pytest.raises(NexusError):
        Scenario(Console(file=io.StringIO()), tmp_path, [], {}).run(timeout=60)
    assert config_file.read_text() == "port = 8901"
    assert not (tmp_path / "todo-project").exists()


def test_public_evidence_marks_simulation_and_excludes_cli_text(tmp_path):
    scenario = Scenario(Console(file=io.StringIO()), tmp_path, [], {})
    scenario.nexus = Nexus(config.load(tmp_path / "home", database_url=""))
    scenario._add_agents()
    private = "private-diagnostic"
    with scenario.nexus.store.write() as tx:
        tx.update(db.agents, "alpha", version=f"1.2.3 | {private}")
    doc = scenario._evidence({"state": "blocked", "runs": []}, None)
    assert private not in doc
    assert "simulated" in doc.lower()


def test_live_demo_stages_the_work_without_changing_the_checks(tmp_path, monkeypatch):
    from nexus.demo import objective

    scenario = Scenario(Console(file=io.StringIO()), tmp_path, ["codex", "claude-code"], {})
    monkeypatch.setattr(scenario, "_add_agents", lambda: None)
    monkeypatch.setattr(scenario, "_start_daemon", lambda: None)

    def inspect(self, project_id, spec):
        assert "Start" in spec.description and "Continue" in spec.description
        assert "add" in spec.description and "list" in spec.description
        original = objective()
        assert spec.tasks == original.tasks
        assert spec.checks == original.checks
        assert spec.protected_files == original.protected_files
        raise StopIteration

    monkeypatch.setattr(Nexus, "create_objective", inspect)
    with pytest.raises(StopIteration):
        scenario.run(timeout=5)
