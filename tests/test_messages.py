"""Every message a person can see has a Russian wording."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

import nexus
from nexus import messages, plan
from nexus.agents.registry import ADAPTERS
from nexus.db import runs
from nexus.engine import runs as engine_runs
from nexus.engine import states
from nexus.messages import TEXTS
from nexus.util import NexusError

ROOT = Path(nexus.__file__).parent
SOURCES = {path: ast.parse(path.read_text()) for path in ROOT.rglob("*.py") if "acceptance" not in path.parts}
INTERNAL = {"mcp_server.py"}  # read by agents
REFUSALS = ("NexusError", "Conflict", "NotFound", "Forbidden", "AlreadyRunning")


def calls(*names: str):
    for path, tree in SOURCES.items():
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
                if name in names and node.args:
                    yield path.relative_to(ROOT).as_posix(), node


def literals(node: ast.AST) -> set[str]:
    """All string constants in an expression, so that `"a" if x else "b"` counts for both."""
    return {n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)}


def test_errors():
    missing = []
    for path, call in calls(*REFUSALS):
        if path in INTERNAL or isinstance(call.args[0], ast.JoinedStr):
            continue
        missing += [(path, call.lineno, t) for t in literals(call.args[0]) if t not in TEXTS["error"]]
    assert not missing


def test_details():
    """What is kept with a run or an agent. Without a translation the text itself is shown."""
    adapter = ADAPTERS["codex"]({})
    for text in ("the supervisor process disappeared", "Codex could not be started: no such file"):
        assert re.search("[а-я]", messages.detail(text)), text
    assert f"`{adapter.login_hint}`" in messages.detail(
        f"Codex is not signed in with ChatGPT. Run `{adapter.login_hint}`"
    )


def test_events():
    kinds = {k for _, call in calls("event") for k in literals(call.args[0]) if re.fullmatch(r"[a-z]+\.[a-z]+", k)}
    assert len(kinds) > 25 and kinds <= set(TEXTS["event"]), kinds - set(TEXTS["event"])


def test_codes():
    assert set(states.TASK_FLOW) <= set(TEXTS["task_state"])
    assert set(states.OBJECTIVE_FLOW) <= set(TEXTS["objective_state"])
    outcomes = {*engine_runs.FAILURES, *engine_runs.INTENT_OUTCOME.values()}
    source = (ROOT / "engine" / "runs.py").read_text()
    outcomes |= set(re.findall(r'return "(\w+)",', source.split("def outcome")[1].split("def close")[0]))
    assert len(outcomes) >= 14 and outcomes <= set(TEXTS["outcome"])
    assert outcomes - {"cancelled"} <= set(TEXTS["reason"])  # a cancelled task does not wait for anything
    engine = (ROOT / "engine" / "engine.py").read_text()
    codes = set(re.findall(r'(?:_requeue|_block)\(tx, task, "(\w+)"', engine)) | set(
        re.findall(r'why = "(\w+)"', engine)
    )
    codes |= set(re.findall(r'"code": "(\w+)"', engine + (ROOT / "engine" / "selection.py").read_text()))
    assert len(codes) > 8 and codes <= set(TEXTS["reason"]) | set(TEXTS["why_review"]), codes
    chosen = set(re.findall(r'c\.reason = "(\w+)"', (ROOT / "engine" / "selection.py").read_text()))
    assert {*chosen, "quota", "needs_authorization"} == set(TEXTS["candidate"])
    assert set(ADAPTERS) == set(TEXTS["adapter_note"])
    assert {a.capabilities.status for a in ADAPTERS.values()} <= set(TEXTS["adapter_status"])
    assert "stop_intent" in runs.c and set(engine_runs.INTENT_OUTCOME) == set(TEXTS["stop_intent"])


def test_templates_refer_to_existing_sections():
    for section, entries in TEXTS.items():
        for code, template in entries.items():
            for name, target in re.findall(r"\{(\w+)(?::(\w+))?\}", template):
                assert not target or target == "time" or target in TEXTS, (section, code, target)
                assert section != "error" or "{" + name + "}" in code, (code, name)


def test_texts_that_are_stored_in_english():
    """Reasons that are kept with a run or an agent are translated when they are shown."""
    source = "".join(path.read_text() for path in SOURCES)
    for english in TEXTS["detail"]:
        assert any(part in source for part in re.split(r"\{\w+\}", english) if len(part) > 6), english
    assert messages.detail("no output for 900 s") == "ничего не выводил 900 с"
    assert messages.detail("ended with exit code 1 and without a result").endswith("с кодом 1 и не дала результата")
    assert messages.detail("/x is not a directory") == "/x: такого каталога нет"  # a refusal, kept as text
    assert messages.detail("npm: command not found") == "npm: command not found"
    event = {"type": "run.finished", "data": {"kind": "work", "outcome": "timeout", "error": "no output for 900 s"}}
    assert messages.event(event) == "Окончено: работа — истекло время: ничего не выводил 900 с"


def test_filling():
    assert messages.fill("a[ b {x}]", {"x": None}) == "a"
    assert messages.fill("a[ b {x}]", {"x": 1}) == "a b 1"
    assert messages.fill("{s:task_state}", {"s": "done"}) == "готова"
    assert messages.error(NexusError("This run is {state}", state="finished")) == "Этот запуск уже завершён"
    assert messages.error(NexusError("Something {new}", new="else")) == "Something else"


def test_plan_problems_are_explained():
    with pytest.raises(NexusError) as caught:
        plan.validate({"title": "x", "tasks": [{"key": "a", "title": "A", "depends_on": ["b"]}], "speed": 1})
    text = messages.error(caught.value)
    assert "speed: такого поля нет" in text
    with pytest.raises(NexusError) as caught:
        plan.validate({"title": "x", "tasks": [{"key": "a", "title": "A", "depends_on": ["b"]}]})
    assert "зависит от неизвестных задач: b" in messages.error(caught.value)


def test_api_field_names_are_in_russian():
    for field in (
        "pool_id",
        "adapter",
        "billing",
        "provider",
        "summary",
        "approve",
        "comment",
        "kind",
        "agent_id",
        "id",
        "capabilities",
        "config",
        "enabled",
        "complete",
        "patch",
        "archive_base64",
        "plan_yaml",
        "spec",
        "instruction",
        "status",
        "create",
    ):
        assert messages.place(f"body.{field}") != field, field
