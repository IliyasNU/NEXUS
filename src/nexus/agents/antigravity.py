"""Google Antigravity CLI (`agy`).

Written from the official changelog and documentation excerpts and tested against recorded-format
samples only: the binary could not be installed on the build machine. Hence `experimental`.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Iterator
from typing import Any

from ..util import clip
from .base import Adapter, Capabilities, Event, Job, Launch, Probe, classify, extract_reset_at, json_line

BRIEF = (
    "Read the file .nexus/BRIEF.md in the current directory and carry out the assignment described there completely."
)


class Antigravity(Adapter):
    name = "antigravity"
    title = "Google Antigravity CLI"
    provider = "google"
    executable = "agy"
    install_hint = "curl -fsSL https://antigravity.google/cli/install.sh | bash"
    login_hint = "agy login"
    capabilities = Capabilities(
        automated=True, structured_output=True, usage=True, quota=True, status="experimental",
        note="Not yet run against the real program. Keep paid AI credits switched off in its settings.",
    )  # fmt: skip

    def state_paths(self) -> list[str]:
        # The first of these belongs to Gemini CLI as well. Directories inside of it count only if they are listed.
        shared = ["~/.gemini", "~/.gemini/antigravity-cli", "~/.gemini/antigravity"]
        return [*shared, "~/.antigravity", "~/.config/antigravity", "~/.local/share/antigravity"]

    def launch(self, job: Job) -> Launch:
        # In our sandbox nothing outside the workspace can be changed, so commands need no further approval.
        # Without it, the CLI's own sandbox is used and commands it would ask about are denied.
        if job.kind != "work" and not job.isolated:
            permissions = ["--mode", "plan", "--sandbox"]
        elif job.isolated:
            permissions = ["--dangerously-skip-permissions"]
        else:
            permissions = ["--mode", "accept-edits", "--sandbox"]
        # The prompt is an argument here, which others can see in the process list, so it only points to the brief.
        argv = [self.program, "-p", BRIEF, "--output-format", "stream-json", *permissions]
        if model := self.config.get("model"):
            argv += ["--model", str(model)]
        if effort := self.config.get("effort"):
            argv += ["--effort", str(effort)]
        if job.schema:
            argv += ["--json-schema", json.dumps(job.schema)]
        return Launch(argv, self.environment(job.billing))

    def parse(self, stream: str, line: str) -> list[Event]:
        stripped = line.lstrip()
        if stream == "stderr" and stripped.startswith("AGY_ERROR:"):
            return [_parse_error(stripped.removeprefix("AGY_ERROR:").strip(), line)]
        raw = json_line(line)
        if raw is None or stream != "stdout":
            return self.plain(stream, line)
        match raw.get("event") or raw.get("type"):
            case "init":
                return [Event("session", str(raw.get("model") or ""), {"id": raw.get("conversation_id")})]
            case "step_update":
                return _step(raw)
            case "result":
                inner = raw.get("result")
                return _result(inner if isinstance(inner, dict) else raw)
        return []

    def probe(self) -> Probe:
        probe = self.installed_version()
        if probe.status != "ready":
            return probe
        try:
            status = self.run_quick("login", "--status")
        except (OSError, subprocess.TimeoutExpired):
            return Probe("error", probe.version, "CLI status check failed")
        if status.returncode != 0:
            return Probe("not_signed_in", probe.version, f"Sign in with `{self.login_hint}`")
        return Probe("ready", probe.version, "signed in")

    def read_quota(self) -> list[dict[str, Any]] | None:
        try:
            result = self.run_quick("usage", "--output-format", "json")
            if result.returncode:
                return None
            answer = json.loads(result.stdout)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return None
        windows = []
        for bucket in _find(answer, "remaining_fraction"):
            left = bucket["remaining_fraction"]
            if type(left) not in (int, float) or not 0 <= left <= 1:
                continue
            name = next((bucket[k] for k in ("name", "label", "display_name", "id") if bucket.get(k)), "limit")
            reset = next((bucket[k] for k in ("resets_at", "reset_time", "reset_at") if bucket.get(k)), None)
            windows.append({"name": str(name), "used": 1 - left, "resets_at": reset})
        return windows or None


def _step(raw: dict[str, Any]) -> list[Event]:
    if tool := raw.get("tool_info"):
        parameters = json.dumps(tool.get("parameters") or {}, ensure_ascii=False)
        return [Event("tool", clip(f"{tool.get('name', 'tool')} {parameters}", 500), {"tool": tool.get("name")})]
    text = raw.get("text_delta") or raw.get("text") or raw.get("content")
    if isinstance(text, str) and text.strip():
        return [Event("message", text, {"delta": "text_delta" in raw})]
    return []


def _result(raw: dict[str, Any]) -> list[Event]:
    used = raw.get("usage") or {}
    usage = {
        "input_tokens": used.get("input_tokens", 0),
        "cached_tokens": used.get("cache_read_tokens", 0),
        "output_tokens": used.get("output_tokens", 0) + used.get("thinking_tokens", 0),
        "source": "reported",
    }
    ok = raw.get("status") == "SUCCESS"
    events = [Event("usage", data=usage)] if used else []
    if not ok:
        error_payload = {k: v for k, v in raw.items() if k not in ("usage", "structured_output", "response")}
        fallback = str(raw.get("error") or raw.get("finished_reason") or raw.get("status") or "failed")
        events.append(_parse_error(error_payload, fallback))
    final: dict[str, Any] = {"ok": ok}
    if isinstance(raw.get("structured_output"), dict):
        final["structured"] = raw["structured_output"]
    return [*events, Event("final", str(raw.get("response") or ""), final)]


def _error_messages(payload: Any) -> list[str]:
    found: list[str] = []
    if isinstance(payload, dict):
        for key in ("message", "detail", "reason", "status", "finished_reason"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                found.append(value.strip())
        for key in ("error", "details"):
            if key in payload:
                found.extend(_error_messages(payload[key]))
    elif isinstance(payload, list):
        for item in payload:
            found.extend(_error_messages(item))
    elif isinstance(payload, str) and payload.strip():
        found.append(payload.strip())
    return found


def _parse_error(payload: Any, fallback: str = "") -> Event:
    """Classify an AGY_ERROR line (JSON or text) or failed result and extract resets_at when present."""
    parsed = json_line(payload) if isinstance(payload, str) else payload if isinstance(payload, dict) else None
    if parsed is not None:
        parts = _error_messages(parsed)
        raw_text = json.dumps(parsed, ensure_ascii=False)
        classification_source = " ".join([*parts, raw_text, fallback])
        problem = classify(classification_source)
        message = next((p for p in parts if p), fallback or raw_text)
        data: dict[str, Any] = {}
        if problem.kind == "limit":
            resets_at = extract_reset_at(parsed, " ".join([*parts, fallback]))
            if resets_at is not None:
                data["resets_at"] = resets_at
        return Event(problem.kind, message, data)
    body = payload if isinstance(payload, str) and payload.strip() else fallback
    problem = classify(body)
    if problem.kind == "limit" and (resets_at := extract_reset_at(None, body)) is not None:
        return Event(problem.kind, problem.text, {"resets_at": resets_at})
    return problem


def _find(value: Any, key: str) -> Iterator[dict[str, Any]]:
    if isinstance(value, dict):
        if value.get(key) is not None:
            yield value
        for inner in value.values():
            yield from _find(inner, key)
    elif isinstance(value, list):
        for inner in value:
            yield from _find(inner, key)
