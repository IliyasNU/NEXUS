"""Command lines and output parsing. The samples were recorded from the real programs, ids shortened."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from nexus.agents import base, codex
from nexus.agents.antigravity import Antigravity
from nexus.agents.base import Job, classify, fold
from nexus.agents.claude_code import ClaudeCode
from nexus.agents.codex import Codex
from nexus.agents.gemini_cli import GeminiCli
from nexus.agents.registry import ADAPTERS


def digest(adapter: base.Adapter, *lines: dict | str, stream: str = "stdout") -> dict:
    """What the engine remembers after reading this output."""
    signals: dict = {}
    for line in lines:
        text = line if isinstance(line, str) else json.dumps(line)
        for event in adapter.parse(stream, text):
            fold(signals, event, "2026-12-23T10:00:00.000000Z")
    return signals


def job(tmp_path: Path, kind: str = "work", **more) -> Job:
    (tmp_path / ".nexus").mkdir(exist_ok=True)
    return Job(kind, tmp_path, tmp_path, "the brief", **more)


# -- Claude Code ---------------------------------------------------------------------------------

INIT = {"type": "system", "subtype": "init", "session_id": "s1", "model": "claude", "apiKeySource": "none"}
RESULT = {
    "type": "result", "subtype": "success", "is_error": False, "result": "done", "total_cost_usd": 0.01,
    "usage": {"input_tokens": 2, "cache_creation_input_tokens": 98, "cache_read_input_tokens": 50, "output_tokens": 7},
    "permission_denials": [{"tool_name": "Bash", "tool_input": {"command": "sudo ls"}}],
}  # fmt: skip


def test_claude_success():
    text = {"type": "assistant", "message": {"content": [{"type": "text", "text": "Working"}]}}
    signals = digest(ClaudeCode(), INIT, text, RESULT)
    assert signals["session"] == "s1" and "billing" not in signals and "limit" not in signals
    assert signals["final"] == {"ok": True, "text": "done"}
    assert (signals["usage"]["input_tokens"], signals["usage"]["cached_tokens"]) == (100, 50)
    assert "Not permitted: $ sudo ls" in [e.text for e in ClaudeCode().parse("stdout", json.dumps(RESULT))]


def test_claude_quota_report_and_rejection():
    windows = {
        "five_hour": {"utilization": 1, "resetsAt": 1798029898},
        "seven_day": {"utilization": 0.3, "resetsAt": 1798077600},
    }
    info = {"status": "rejected", "resetsAt": 1798029898, "rateLimitType": "five_hour", "isUsingOverage": False}
    event = {"type": "rate_limit_event", "rate_limit_info": {**info, "unifiedWindows": windows}}
    # A run that dies on a limit still says "success".
    ended = {**RESULT, "is_error": True, "result": "You've hit your 5-hour limit · resets 12:44pm (UTC)"}
    signals = digest(ClaudeCode(), INIT, event, ended)
    assert signals["limit"]["resets_at"] == 1798029898
    assert signals["quota"]["windows"][1] == {"name": "seven_day", "used": 0.3, "resets_at": 1798077600}
    assert signals["final"]["ok"] is False
    assert digest(ClaudeCode(), ended)["limit"]["message"].startswith("You've hit")  # also without the event


@pytest.mark.parametrize(
    "line",
    [
        {**INIT, "apiKeySource": "ANTHROPIC_API_KEY"},
        {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "isUsingOverage": True}},
    ],
)
def test_claude_paid_usage_is_recognised(line):
    assert "billing" in digest(ClaudeCode(), line)


def test_claude_command_line(tmp_path):
    adapter = ClaudeCode({"model": "sonnet"})
    boxed = adapter.launch(job(tmp_path, isolated=True))
    assert boxed.stdin == "the brief" and "the brief" not in boxed.argv
    assert boxed.argv[boxed.argv.index("--allowedTools") + 1] == "Bash"
    assert "--max-budget-usd" not in boxed.argv
    open_ = adapter.launch(job(tmp_path, commands=["npm test"]))
    assert "Bash(npm test *)" in open_.argv and "Bash" not in open_.argv
    review = adapter.launch(job(tmp_path, "review", schema={"type": "object"}, billing="api", budget_usd=1.5))
    assert review.argv[review.argv.index("--tools") + 1] == "Bash,Read,Glob,Grep"
    assert review.argv[review.argv.index("--max-budget-usd") + 1] == "1.50"


# -- Codex ---------------------------------------------------------------------------------------


def test_codex_success():
    command = {"id": "1", "type": "command_execution", "command": "ls", "aggregated_output": "a\n", "exit_code": 0}
    signals = digest(
        Codex(),
        {"type": "thread.started", "thread_id": "t1"},
        {"type": "turn.started"},
        {"type": "item.started", "item": {**command, "status": "in_progress"}},
        {"type": "item.completed", "item": command},
        {"type": "item.completed", "item": {"id": "2", "type": "agent_message", "text": "All done"}},
        {"type": "turn.completed", "usage": {"input_tokens": 100, "cached_input_tokens": 40, "output_tokens": 20}},
    )
    assert signals["session"] == "t1"
    assert signals["final"] == {"ok": True, "text": "All done"}
    assert signals["usage"] == {"input_tokens": 60, "cached_tokens": 40, "output_tokens": 20, "source": "reported"}


def test_codex_limit():
    message = "You’ve hit your usage limit. Upgrade to Pro (https://chatgpt.com/explore/pro) or try again at 12:44 PM."
    signals = digest(
        Codex(), {"type": "error", "message": message}, {"type": "turn.failed", "error": {"message": message}}
    )
    assert signals["final"]["ok"] is False
    assert datetime.fromtimestamp(signals["limit"]["resets_at"]).strftime("%H:%M") == "12:44"


def test_codex_reset_times():
    now = datetime(2026, 12, 23, 23, 30)
    assert codex._reset_time("or try again at 12:10 AM.", now) == datetime(2026, 12, 24, 0, 10).timestamp()
    assert codex._reset_time("Try again at Jan 2nd, 2027 3:05 PM.", now) == datetime(2027, 1, 2, 15, 5).timestamp()
    assert codex._reset_time("Please wait.", now) is None


@pytest.mark.parametrize(
    ("status", "allowed"),
    [("Logged in using ChatGPT", True), ("Logged in using an API key - sk-***", False), ("Not logged in", False)],
)
def test_codex_only_starts_on_a_chatgpt_sign_in(tmp_path, monkeypatch, status, allowed):
    monkeypatch.setattr(Codex, "_login_status", lambda self: status)
    if allowed:
        argv = Codex().launch(job(tmp_path, schema={"type": "object"})).argv
        assert argv[-1] == "-" and "--output-schema" in argv
        assert not any("forced_login_method" in part for part in argv)  # would sign the user out on a mismatch
    else:
        with pytest.raises(Exception, match="not signed in with ChatGPT"):
            Codex().launch(job(tmp_path))


# -- Antigravity and Gemini: formats from documentation and source code ---------------------------


def test_antigravity():
    signals = digest(
        Antigravity(),
        {"event": "init", "conversation_id": "c1"},
        {
            "event": "step_update",
            "step_type": "TOOL_CALL",
            "tool_info": {"name": "write_file", "parameters": {"path": "a"}},
        },
        {"event": "step_update", "text_delta": "All "},
        {"event": "step_update", "text_delta": "done"},
        {
            "event": "result",
            "result": {"status": "SUCCESS", "usage": {"input_tokens": 5, "output_tokens": 2, "thinking_tokens": 1}},
        },
    )
    assert signals["session"] == "c1" and signals["final"] == {"ok": True, "text": "All done"}
    assert signals["usage"]["output_tokens"] == 3
    failed = digest(Antigravity(), 'AGY_ERROR: {"status": "RESOURCE_EXHAUSTED", "code": 429}', stream="stderr")
    assert "limit" in failed


def test_gemini():
    signals = digest(
        GeminiCli(),
        {"type": "init", "session_id": "g1", "model": "gemini"},
        {"type": "message", "role": "user", "content": "the brief"},
        {"type": "message", "role": "assistant", "content": "Looking", "delta": True},
        {"type": "tool_use", "tool_name": "read_file", "tool_id": "1", "parameters": {"path": "a"}},
        {"type": "message", "role": "assistant", "content": "Fin", "delta": True},
        {"type": "message", "role": "assistant", "content": "ished", "delta": True},
        {"type": "result", "status": "success", "stats": {"input_tokens": 5, "output_tokens": 2}},
    )
    assert signals["final"] == {"ok": True, "text": "Finished"}


# -- all of them -----------------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(ADAPTERS))
@pytest.mark.parametrize(
    "line", ["", "plain text", "[]", "null", "{}", '{"type": "result"}', '{"type": 5}', '{"event": "result"}']
)
def test_unexpected_output_is_survived(name, line):
    for stream in ("stdout", "stderr"):
        ADAPTERS[name]().parse(stream, line)


def test_windows_programs_are_not_mistaken_for_installed_ones(monkeypatch):
    """WSL appends the Windows PATH, and a `codex` that npm installed on Windows cannot run in Linux."""
    monkeypatch.setenv("PATH", "/usr/bin:/mnt/c/Users/me/AppData/Roaming/npm:/mnt/data/bin:/bin")
    assert Codex().environment("subscription")["PATH"] == "/usr/bin:/mnt/data/bin:/bin"


@pytest.mark.parametrize(
    ("message", "kind"),
    [
        ("You've hit your 5-hour limit · resets 12:44pm (UTC)", "limit"),
        ("You've hit your weekly limit", "limit"),
        ("You’ve hit your usage limit. Try again at 5:00 PM", "limit"),
        ("Not logged in · Please run /login", "auth"),
        ("Rate limit reached for tokens per min. Please try again in 2s", "transient"),
        ("Selected model is at capacity. Please try a different model.", "transient"),
        ("unexpected status 503 Service Unavailable", "transient"),
        ("SyntaxError: invalid syntax", "error"),
    ],
)
def test_error_texts(message, kind):
    assert classify(message).kind == kind
