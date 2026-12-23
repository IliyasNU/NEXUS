"""Gemini CLI. Personal Google plans ended here on 2026-06-18; use the Antigravity adapter for those."""

from __future__ import annotations

import json
from typing import Any

from ..util import clip
from .base import Adapter, Capabilities, Event, Job, Launch, Probe, classify, json_line


class GeminiCli(Adapter):
    name = "gemini-cli"
    title = "Gemini CLI"
    provider = "google"
    executable = "gemini"
    install_hint = "npm install -g @google/gemini-cli"
    login_hint = "gemini"
    capabilities = Capabilities(
        automated=True, usage=True, status="experimental",
        note="Only for Gemini Code Assist Standard or Enterprise. Personal plans moved to Antigravity CLI.",
    )  # fmt: skip

    def state_paths(self) -> list[str]:
        return ["~/.gemini"]

    def launch(self, job: Job) -> Launch:
        mode = "yolo" if job.isolated else "auto_edit" if job.kind == "work" else "default"
        argv = [self.program, "-p", "Carry out the assignment above.", "--output-format", "stream-json"]
        argv += ["--approval-mode", mode, "--skip-trust", "-e", "none"]
        if model := self.config.get("model"):
            argv += ["--model", str(model)]
        return Launch(argv, self.environment(job.billing), job.prompt)

    def parse(self, stream: str, line: str) -> list[Event]:
        raw = json_line(line) if stream == "stdout" else None
        if raw is None:
            return self.plain(stream, line)
        match raw.get("type"):
            case "init":
                return [Event("session", str(raw.get("model") or ""), {"id": raw.get("session_id")})]
            case "message" if raw.get("role") == "assistant":
                return [Event("message", str(raw.get("content") or ""), {"delta": bool(raw.get("delta"))})]
            case "tool_use":
                arguments = json.dumps(raw.get("parameters") or {}, ensure_ascii=False)
                return [Event("tool", clip(f"{raw.get('tool_name')} {arguments}", 500), {"tool": raw.get("tool_name")})]
            case "tool_result":
                text = (raw.get("error") or {}).get("message") or raw.get("output") or ""
                return [Event("tool_result", clip(str(text), 2000), {"ok": raw.get("status") == "success"})]
            case "error":
                return [Event("note", str(raw.get("message") or ""))]
            case "result":
                return self._result(raw)
        return []

    def _result(self, raw: dict[str, Any]) -> list[Event]:
        stats = raw.get("stats") or {}
        usage = {k: stats.get(k, 0) for k in ("input_tokens", "output_tokens")} | {"source": "reported"}
        ok = raw.get("status") == "success"
        events = [Event("usage", data=usage)]
        if not ok:
            events.append(classify(str((raw.get("error") or {}).get("message") or "failed")))
        return [*events, Event("final", data={"ok": ok})]  # the text is the last message

    def probe(self) -> Probe:
        probe = self.installed_version()
        if probe.status == "ready":
            probe.detail = "the sign-in cannot be checked without a model call"
        return probe
