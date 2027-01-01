"""OpenAI Codex CLI, run with `codex exec` on a ChatGPT sign-in."""

from __future__ import annotations

import json
import re
import subprocess
import threading
from datetime import datetime, timedelta
from typing import Any

from ..util import NexusError, clip, from_epoch, write_json
from .base import Adapter, Capabilities, Event, Job, Launch, Probe, classify, extract_reset_at, json_line

SUBSCRIPTION = "Logged in using ChatGPT"


class Codex(Adapter):
    name = "codex"
    title = "OpenAI Codex"
    provider = "openai"
    executable = "codex"
    install_hint = "curl -fsSL https://chatgpt.com/codex/install.sh | sh"
    login_hint = "codex login"
    usual_paths = ("~/.codex",)
    home_variable = "CODEX_HOME"
    capabilities = Capabilities(
        automated=True, structured_output=True, usage=True, quota=True, status="contract-tested",
        note="Quota is read from the Codex app server. Costs are not reported, so paid API use is not supported.",
    )  # fmt: skip

    def state_paths(self) -> list[str]:
        return [self.elsewhere() or "~/.codex"]

    def launch(self, job: Job) -> Launch:
        # Checked before every run: with an API key stored, the same command would cost money. Codex has a
        # setting that enforces the login method, but on a mismatch it signs the user out.
        if not self.config.get("skip_login_check") and SUBSCRIPTION not in self._login_status().splitlines():
            raise NexusError("Codex is not signed in with ChatGPT. Run `{command}`", command=self.login_hint)
        argv = [self.program, "exec", "--json", "--color", "never", "--ephemeral", "--skip-git-repo-check"]
        argv += ["--ignore-user-config", "--ignore-rules", "--sandbox", "workspace-write", "-C", str(job.workspace)]
        # Nobody is there to approve anything, and parallel work is for NEXUS to plan.
        argv += ["-c", 'approval_policy="never"', "--no-subagents"]
        if self.config.get("network"):
            argv += ["-c", "sandbox_workspace_write.network_access=true"]
        if model := self.config.get("model"):
            argv += ["-m", str(model)]
        if effort := self.config.get("effort"):
            argv += ["--effort", str(effort)]
        if job.schema:
            # Inside the workspace, because the run directory is not visible in the sandbox.
            path = job.workspace / ".nexus" / "answer.schema.json"
            write_json(path, job.schema)
            argv += ["--output-schema", str(path)]
        argv += [str(extra) for extra in self.config.get("arguments", [])]
        return Launch([*argv, "-"], self.environment(job.billing), job.prompt)

    def parse(self, stream: str, line: str) -> list[Event]:
        raw = json_line(line) if stream == "stdout" else None
        if raw is None:
            return self.plain(stream, line)
        match raw.get("type"):
            case "thread.started":
                return [Event("session", data={"id": raw.get("thread_id")})]
            case "item.started":
                item = raw.get("item") or {}
                return (
                    [Event("tool", f"$ {item.get('command', '')}", {"tool": "shell"})]
                    if _kind(item) == "command_execution"
                    else []
                )
            case "item.completed":
                return _item(raw.get("item") or {})
            case "item.updated":
                item = raw.get("item") or {}
                return _item(item) if _kind(item) == "todo_list" else []
            case "turn.completed":
                used = raw.get("usage")
                if not isinstance(used, dict) or not used:
                    return [Event("final")]
                usage: dict[str, Any] = {}
                total, cached, output = (used.get(k) for k in ("input_tokens", "cached_input_tokens", "output_tokens"))
                if type(cached) is int and cached >= 0:
                    usage["cached_tokens"] = cached
                    if type(total) is int and total >= cached:
                        usage["input_tokens"] = total - cached
                if type(output) is int and output >= 0:
                    usage["output_tokens"] = output
                events = [Event("usage", data={**usage, "source": "reported"})] if usage else []
                return [*events, Event("final")]  # the text is the last message
            case "turn.failed":
                raw_err = raw.get("error")
                err: dict[str, Any] = raw_err if isinstance(raw_err, dict) else {}
                message = str(err.get("message") or "the turn failed")
                problem = classify(message)
                if problem.kind == "limit":
                    problem.data["resets_at"] = _reset_time(message) or extract_reset_at(err, message)
                return [problem, Event("final", message, {"ok": False})]
            case "error":
                # Also used for "Reconnecting...", which is not the end: `turn.failed` is.
                return [Event("note", str(raw.get("message") or ""))]
        return []

    def probe(self) -> Probe:
        probe = self.installed_version()
        if probe.status != "ready":
            return probe
        if self.config.get("skip_login_check"):  # for a model provider of its own, as in the tests
            return Probe("ready", probe.version, "sign-in not checked")
        try:
            status = self._login_status()
        except NexusError:
            return Probe("error", probe.version, "CLI status check failed")
        if SUBSCRIPTION in status.splitlines():
            return Probe("ready", probe.version, "signed in with ChatGPT")
        return Probe("not_signed_in", probe.version, f"Sign in with `{self.login_hint}`")

    def _login_status(self) -> str:
        try:
            out = self.run_quick("login", "status")
        except (OSError, subprocess.TimeoutExpired) as error:
            raise NexusError("Codex could not be started: {error}", error=error) from error
        return out.stdout + "\n" + out.stderr if out.returncode == 0 else ""

    def read_quota(self) -> list[dict[str, Any]] | None:
        """Ask the app server, which knows the limits without spending any."""
        answer = self._app_server("account/rateLimits/read")
        snapshot = (answer or {}).get("rateLimits")
        if not isinstance(snapshot, dict):
            return None
        windows = []
        for key in ("primary", "secondary"):
            window = snapshot.get(key)
            if not isinstance(window, dict):
                continue
            used = window.get("usedPercent")
            if isinstance(used, bool) or not isinstance(used, int | float) or not 0 <= used < float("inf"):
                continue
            name = _window_name(window.get("windowDurationMins")) or key
            seconds = window.get("resetsAt")
            try:
                reset = from_epoch(seconds) if type(seconds) in (int, float) else None
            except (OverflowError, ValueError, OSError):
                reset = None
            windows.append({"name": name, "used": min(used, 100) / 100, "resets_at": reset})
        return windows or None

    def _app_server(self, method: str, timeout: float = 15) -> dict[str, Any] | None:
        """One JSON-RPC call over standard input and output."""
        calls = [
            {"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "nexus", "version": "0"}}},
            {"method": "initialized"},
            {"id": 2, "method": method},
        ]
        try:
            process = subprocess.Popen(
                [self.program, "app-server"], env=self.environment("subscription"), text=True,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            )  # fmt: skip
        except OSError:
            return None
        assert process.stdin and process.stdout
        timer = threading.Timer(timeout, process.kill)
        timer.start()
        try:
            process.stdin.write("".join(json.dumps(call) + "\n" for call in calls))
            process.stdin.flush()
            for line in process.stdout:
                answer = json_line(line)
                if answer and answer.get("id") == 2:
                    result = answer.get("result")
                    return result if isinstance(result, dict) else None
        except OSError:
            pass
        finally:
            timer.cancel()
            process.kill()
            process.wait()
        return None


def _kind(item: dict[str, Any]) -> str:
    return str(item.get("type") or item.get("item_type") or "")


def _item(item: dict[str, Any]) -> list[Event]:
    match _kind(item):
        case "agent_message":
            return [Event("message", str(item.get("text") or ""))]
        case "command_execution":
            output = clip(str(item.get("aggregated_output") or ""), 2000, tail=True)
            return [
                Event("tool_result", output, {"ok": item.get("exit_code") == 0, "exit_code": item.get("exit_code")})
            ]
        case "file_change":
            changes = [f"{c.get('kind', 'update')} {c.get('path', '')}" for c in item.get("changes") or []]
            return [Event("tool", ", ".join(changes), {"tool": "edit", "ok": item.get("status") != "failed"})]
        case "mcp_tool_call":
            return [Event("tool", f"{item.get('server')}/{item.get('tool')}", {"tool": "mcp"})]
        case "web_search":
            return [Event("tool", f"search: {item.get('query', '')}", {"tool": "web_search"})]
        case "todo_list":
            items = [{"text": str(i.get("text")), "done": bool(i.get("completed"))} for i in item.get("items") or []]
            return [Event("todo", data={"items": items})]
        case "error":
            return [Event("note", str(item.get("message") or ""))]
    return []


def _reset_time(message: str, now: datetime | None = None) -> float | None:
    """The message ends in "try again at 3:05 PM" or "try again at Dec 24th, 2026 3:05 PM", in local time."""
    found = re.search(r"again at (?:(\w{3}) (\d+)\w\w, (\d{4}) )?(\d+:\d\d [AP]M)", message)
    if not found:
        return None
    now = now or datetime.now()
    month, day, year, clock = found.groups()
    date = f"{month} {day} {year}" if month else now.strftime("%b %d %Y")
    try:
        moment = datetime.strptime(f"{date} {clock}", "%b %d %Y %I:%M %p")
    except ValueError:
        return None
    if not month and moment < now - timedelta(minutes=1):
        moment += timedelta(days=1)
    return moment.timestamp()


def _window_name(minutes: Any) -> str | None:
    if type(minutes) not in (int, float) or not 0 < minutes < float("inf"):
        return None
    return {300: "five_hour", 10080: "seven_day"}.get(int(minutes), f"{int(minutes)} min")
