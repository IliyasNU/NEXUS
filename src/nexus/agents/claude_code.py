"""Claude Code, run headless with the user's own sign-in."""

from __future__ import annotations

import json
import subprocess
from typing import Any

from ..util import clip
from .base import Adapter, Capabilities, Event, Job, Launch, Probe, classify, extract_reset_at, json_line

EDITING = ["Edit", "Write"]
READING = ["Bash", "Read", "Glob", "Grep"]


class ClaudeCode(Adapter):
    name = "claude-code"
    title = "Claude Code"
    provider = "anthropic"
    executable = "claude"
    install_hint = "curl -fsSL https://claude.ai/install.sh | bash"
    login_hint = "claude auth login"
    usual_paths = ("~/.claude", "~/.claude.json")
    home_variable = "CLAUDE_CONFIG_DIR"
    capabilities = Capabilities(
        automated=True, structured_output=True, usage=True, quota=True, cost=True, status="verified",
        note="Quota is reported while a run is going. Costs are Claude Code's own estimate.",
    )  # fmt: skip

    def state_paths(self) -> list[str]:
        return [self.elsewhere() or "~/.claude"]

    def config_paths(self) -> list[str]:
        # Parallel runs must not fight over the user's main config file. With a directory of its own it is in there.
        return [] if self.elsewhere() else ["~/.claude.json"]

    def launch(self, job: Job) -> Launch:
        work = job.kind == "work"
        # Safe mode: hooks, plugins and MCP servers of the user or the project do not run. A hook could
        # have been planted by an earlier agent. CLAUDE.md is mentioned in the brief instead.
        argv = [self.program, "-p", "--output-format", "stream-json", "--verbose", "--safe-mode"]
        argv += ["--strict-mcp-config", "--no-session-persistence"]
        argv += ["--tools", ",".join(READING + (EDITING if work else []))]
        argv += ["--permission-mode", "acceptEdits" if work else "dontAsk", "--permission-prompts", "none"]
        # In our sandbox a shell command cannot do harm outside the workspace. Without it, only what the user listed.
        allowed = ["Bash"] if job.isolated else [r for c in job.commands for r in (f"Bash({c})", f"Bash({c} *)")]
        if allowed:
            argv += ["--allowedTools", *allowed]
        if model := self.config.get("model"):
            argv += ["--model", str(model)]
        if effort := self.config.get("effort"):
            argv += ["--effort", str(effort)]
        if job.schema:
            argv += ["--json-schema", json.dumps(job.schema)]
        if job.budget_usd is not None:
            argv += ["--max-budget-usd", f"{job.budget_usd:.2f}"]
        return Launch(argv, self.environment(job.billing), job.prompt)

    def parse(self, stream: str, line: str) -> list[Event]:
        raw = json_line(line)
        if raw is None:
            return self.plain(stream, line)
        match raw.get("type"):
            case "system":
                return self._system(raw)
            case "assistant":
                return [e for block in _blocks(raw) if (e := _assistant(block))]
            case "user":
                return [_tool_result(b) for b in _blocks(raw) if b.get("type") == "tool_result"]
            case "rate_limit_event":
                return self._rate_limit(raw.get("rate_limit_info") or {})
            case "result":
                return self._result(raw)
        return []

    def _system(self, raw: dict[str, Any]) -> list[Event]:
        if raw.get("subtype") == "init":
            source = raw.get("apiKeySource", "none")
            events = [
                Event("session", str(raw.get("model", "")), {"id": raw.get("session_id"), "model": raw.get("model")})
            ]
            if source not in ("none", None):
                events.append(Event("billing", f"Claude Code uses an API key ({source}) instead of the subscription"))
            return events
        if raw.get("subtype") == "api_retry":
            limit = raw.get("usage_limit") or {}
            if limit:
                return [Event("limit", "Usage limit reached", {"resets_at": extract_reset_at(limit)})]
            if raw.get("error") == "authentication_failed":
                return [Event("auth", "Claude Code is not signed in")]
            return [Event("note", f"Retrying after: {raw.get('error') or 'API error'}")]
        return []

    def _rate_limit(self, info: dict[str, Any]) -> list[Event]:
        reported = info.get("unifiedWindows")
        if not isinstance(reported, dict):
            reported = {}
        if not reported and info.get("rateLimitType"):
            reported[info["rateLimitType"]] = info
        windows = [
            {"name": name, "used": w.get("utilization"), "resets_at": w.get("resetsAt")}
            for name, w in reported.items()
            if isinstance(w, dict) and type(w.get("utilization")) in (int, float) and 0 <= w["utilization"] <= 1
        ]
        events = [Event("quota", data={"windows": windows})] if windows else []
        if info.get("isUsingOverage"):
            events.append(
                Event("billing", "The plan limit is used up and Claude Code has switched to paid extra usage")
            )
        elif info.get("status") == "rejected":
            events.append(Event("limit", "Usage limit reached", {"resets_at": info.get("resetsAt")}))
        return events

    def _result(self, raw: dict[str, Any]) -> list[Event]:
        used = raw.get("usage")
        usage: dict[str, Any] = {}
        if isinstance(used, dict):
            plain, created = used.get("input_tokens"), used.get("cache_creation_input_tokens", 0)
            if type(plain) is int and plain >= 0 and type(created) is int and created >= 0:
                usage["input_tokens"] = plain + created
            for field, key in (("cache_read_input_tokens", "cached_tokens"), ("output_tokens", "output_tokens")):
                value = used.get(field)
                if type(value) is int and value >= 0:
                    usage[key] = value
        if raw.get("total_cost_usd") is not None:
            usage["cost_usd"] = raw["total_cost_usd"]
        events = [Event("usage", data={**usage, "source": "reported"})] if usage else []
        for denial in raw.get("permission_denials") or []:
            events.append(
                Event("note", f"Not permitted: {_describe(denial.get('tool_name'), denial.get('tool_input'))}")
            )
        text = str(raw.get("result") or "")
        # A run that hits a limit still reports subtype "success", so `is_error` decides.
        ok = not raw.get("is_error") and raw.get("subtype") == "success"
        if not ok:
            problem = classify(text or str(raw.get("subtype") or "unknown error"))
            if problem.kind == "limit" and (resets_at := extract_reset_at(raw, text)) is not None:
                problem = Event(problem.kind, problem.text, {"resets_at": resets_at})
            events.append(problem)
        final: dict[str, Any] = {"ok": ok}
        if raw.get("structured_output") is not None:
            final["structured"] = raw["structured_output"]
        return [*events, Event("final", text, final)]

    def probe(self) -> Probe:
        probe = self.installed_version()
        if probe.status != "ready":
            return probe
        try:
            result = self.run_quick("auth", "status")
        except (OSError, subprocess.TimeoutExpired):
            return Probe("error", probe.version, "CLI status check failed")
        status = json_line(result.stdout.replace("\n", " ")) or {}
        if (
            result.returncode != 0
            or status.get("loggedIn") is not True
            or ("authMethod" in status and status["authMethod"] not in ("claude.ai", "oauth_token"))
            or status.get("apiKeySource") not in (None, "none")
        ):
            return Probe("not_signed_in", probe.version, f"Sign in with `{self.login_hint}`")
        return Probe("ready", probe.version, f"signed in ({status.get('authMethod', 'unknown')})")


def _blocks(raw: dict[str, Any]) -> list[dict[str, Any]]:
    content = (raw.get("message") or {}).get("content")
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


def _assistant(block: dict[str, Any]) -> Event | None:
    if block.get("type") == "text" and block.get("text", "").strip():
        return Event("message", block["text"])
    if block.get("type") == "tool_use":
        return Event("tool", _describe(block.get("name"), block.get("input")), {"tool": block.get("name")})
    return None


def _describe(name: Any, arguments: Any) -> str:
    arguments = arguments if isinstance(arguments, dict) else {}
    if name == "Bash":
        return f"$ {arguments.get('command', '')}"
    subject = arguments.get("file_path") or arguments.get("pattern") or next(iter(arguments.values()), "")
    return f"{name} {clip(str(subject), 300)}"


def _tool_result(block: dict[str, Any]) -> Event:
    content = block.get("content")
    if isinstance(content, list):
        content = "\n".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
    return Event("tool_result", clip(str(content or ""), 2000), {"ok": not block.get("is_error")})
