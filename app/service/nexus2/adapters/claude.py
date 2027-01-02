"""Claude Code: `claude -p` with JSON lines in both directions. What it really does: docs/nexus-2/probe-results.md."""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..core.types import Window
from ..host.driver import Data, Host
from . import programs
from .programs import Program

NOT_USED = (
    "AskUserQuestion EnterPlanMode ExitPlanMode EnterWorktree ExitWorktree CronCreate CronDelete CronList Task"
).split()
"""Questions are asked in the chat (the window has no form for them), and no helpers start unasked."""
HARMLESS = {"Read", "Glob", "Grep", "LS", "TodoWrite", "TaskCreate", "TaskUpdate", "TaskList", "TaskGet", "BashOutput",
            "TaskOutput", "ToolSearch", "NotebookRead", "StructuredOutput", "ListMcpResourcesTool"}  # fmt: skip
"""Used without asking anybody. Claude Code still asks for reading outside the project, and the core decides."""
KINDS = {
    "Read": "read", "NotebookRead": "read", "LS": "read", "Edit": "edit", "MultiEdit": "edit", "Write": "edit",
    "NotebookEdit": "edit", "Bash": "command", "PowerShell": "command", "Monitor": "command", "Glob": "search",
    "Grep": "search", "WebSearch": "search", "WebFetch": "search",
}  # fmt: skip
TITLES = {"read": "Читает", "edit": "Меняет", "command": "Выполняет", "search": "Ищет", "other": "Использует"}
PLAN_STATES = {"pending": "pending", "in_progress": "active", "completed": "done"}
LIMIT_TEXT = re.compile(r"(usage|session|weekly|5-hour|hit your [\w -]{1,40})[\s-]?limit|limit reached", re.IGNORECASE)


def specification(program: Program, cwd: Path, resume: str | None, model: str | None) -> Data:
    session = str(uuid.uuid4())
    argv = [
        *program.command, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
        "--replay-user-messages", "--include-partial-messages", "--permission-prompts", "host",
        "--permission-prompt-tool", "stdio", "--permission-mode", "manual", "--strict-mcp-config", "--no-chrome",
        "--disallowedTools", ",".join(NOT_USED), *(["--resume", resume] if resume else ["--session-id", session]),
        *(["--model", model] if model else []), *program.options,
    ]  # fmt: skip
    return {"agent": "claude", "argv": argv, "cwd": str(cwd), "resume": resume, "model": model}


async def signed_in(program: Program) -> bool:
    code, text = await programs.ask(program, "auth", "status")
    status = programs.first_json(text)
    return code == 0 and status.get("loggedIn") is True and status.get("authMethod") == "claude.ai"


async def limits(_: Program) -> list[Window] | None:
    return None  # the program says it only while it works (`rate_limit_event`)


class ClaudeDriver:
    def __init__(self, host: Host, spec: Data) -> None:
        self.host = host
        self.block: str | None = None
        self.parts: list[str] = []
        self.blocks = 0
        self.tools: dict[str, Data] = {}
        self.asked: dict[str, Data] = {}
        self.tasks: dict[str, Data] = {}
        self.limits: dict[str, Data] = {}
        self.limited: Data | None = None
        self.said: dict[str, str] = {}
        self.told: set[str] = set()
        self.thinking = False

    def start(self) -> None:
        hooks = {"PreToolUse": [{"matcher": None, "hookCallbackIds": ["nexus"]}]}
        self._control("hello", {"subtype": "initialize", "hooks": hooks})

    def _control(self, request_id: str, request: Data) -> None:
        self.host.write({"type": "control_request", "request_id": request_id, "request": request})

    def _reply(self, request_id: str, response: Data) -> None:
        answer = {"request_id": request_id, "subtype": "success", "response": response}
        self.host.write({"type": "control_response", "response": answer})

    # -- what the service wants --------------------------------------------------------------

    async def begin(self, message_id: str, text: str) -> None:
        self.limited = None
        self._say(message_id, text)

    async def steer(self, message_id: str, text: str) -> None:
        self._say(message_id, text)

    def left_over(self, message_ids: list[str]) -> None:
        self.limited = None  # the program begins the next turn with them by itself

    def _say(self, message_id: str, text: str) -> None:
        number = str(uuid.uuid4())
        self.said[number] = message_id
        self.host.write({
            "type": "user", "message": {"role": "user", "content": text}, "uuid": number, "parent_tool_use_id": None,
        })  # fmt: skip

    async def interrupt(self) -> None:
        self._control(f"stop-{uuid.uuid4()}", {"subtype": "interrupt"})

    def answer(self, permission_id: str, allow: bool, note: str) -> None:
        if not (request := self.asked.pop(permission_id, None)):
            return
        if allow:
            self._reply(permission_id, {"behavior": "allow", "updatedInput": request["input"]})
            return
        text = "Пользователь не разрешил это действие. Не пытайся сделать то же самое другим способом."
        self._reply(permission_id, {"behavior": "deny", "message": f"{text} Комментарий: {note}" if note else text})

    # -- what the program says ---------------------------------------------------------------

    def on(self, message: Data) -> None:
        if message.get("parent_tool_use_id"):
            return  # a helper of the agent talks to the agent, not to the user
        kind = str(message.get("type"))
        if handler := getattr(self, f"_on_{kind}", None):
            handler(message)
        elif kind not in self.told and kind not in ("command_lifecycle", "keep_alive", "tool_progress"):
            self.told.add(kind)
            self.host.emit("notice", {
                "level": "info", "code": "unknown_event", "text": f"Claude Code прислал незнакомое событие «{kind}».",
            })  # fmt: skip

    def _on_control_response(self, message: Data) -> None:
        if (message.get("response") or {}).get("request_id") == "hello":
            self.host.ready()

    def _on_system(self, message: Data) -> None:
        match message.get("subtype"):
            case "init":
                self.host.named(str(message["session_id"]))
                if (source := message.get("apiKeySource")) not in (None, "none"):
                    self.host.give_up(
                        f"Claude Code взял ключ API ({source}), это платно. NEXUS его остановил.", "api_key"
                    )
            case "api_retry":
                self.host.status("network", "Нет ответа от Anthropic, пробует ещё раз")
            case "status" if message.get("status") == "compacting":
                self.host.status("thinking", "Сжимает длинный разговор")

    def _on_stream_event(self, message: Data) -> None:
        event = message.get("event") or {}
        match event.get("type"):
            case "content_block_start":
                content = event.get("content_block") or {}
                if content.get("type") == "text":
                    self._open_block()
                elif content.get("type") == "thinking" and not self.thinking:
                    self.thinking = True
                    self.host.status("thinking", "Думает")
            case "content_block_delta":
                delta = event.get("delta") or {}
                if delta.get("type") == "text_delta" and delta.get("text"):
                    block = self.block or self._open_block()
                    self.parts.append(delta["text"])
                    self.host.emit("text.delta", {"block_id": block, "text": delta["text"]})

    def _open_block(self) -> str:
        self.blocks += 1
        self.block = f"b{self.blocks}-{uuid.uuid4().hex[:8]}"
        self.parts = []
        return self.block

    def _on_assistant(self, message: Data) -> None:
        self.thinking = False
        for content in (message.get("message") or {}).get("content") or []:
            if content.get("type") == "text" and content.get("text"):
                block = self.block or self._open_block()
                self.block = None
                self.host.emit("text.done", {"block_id": block, "text": content["text"]})
            elif content.get("type") == "tool_use":
                self._tool(content)

    def _tool(self, content: Data) -> None:
        name, given = str(content.get("name")), content.get("input") or {}
        self.tools[content["id"]] = {"name": name, "input": given}
        if name == "TodoWrite":
            self._plan(given.get("todos") or [])
            return
        if name in ("TaskCreate", "TaskUpdate"):
            return  # shown as the plan once the program has accepted it
        kind = KINDS.get(name, "other")
        paths = _paths(given)
        what = given.get("description") if kind == "command" else None
        what = what or (paths[0] if paths else None) or given.get("pattern") or given.get("query") or given.get("url")
        data: Data = {"tool_id": content["id"], "kind": kind, "title": f"{TITLES[kind]}: {what or name}"}
        if kind == "command":
            data |= {
                "command": str(given.get("command") or ""),
                "shell": "powershell" if name == "PowerShell" else "bash",
            }
        if paths:
            data["paths"] = paths
        self.host.emit("tool.started", data)
        if kind == "command":
            self.host.status("command", "Выполняет команду")

    def _plan(self, items: list[Data]) -> None:
        self.host.emit("plan.updated", {"items": [
            {"text": str(i.get("content") or i.get("subject") or ""),
             "state": PLAN_STATES.get(str(i.get("status")), "pending")}
            for i in items
        ]})  # fmt: skip

    def _on_user(self, message: Data) -> None:
        if message.get("isReplay"):
            if message_id := self.said.pop(str(message.get("uuid")), None):
                self.host.seen(message_id)
            return
        content = (message.get("message") or {}).get("content")
        for part in content if isinstance(content, list) else []:
            if part.get("type") == "tool_result" and (tool := self.tools.pop(str(part.get("tool_use_id")), None)):
                self._result(part, tool, message.get("tool_use_result"))

    def _result(self, part: Data, tool: Data, details: Any) -> None:
        name, ok, output = tool["name"], not part.get("is_error"), _text(part.get("content"))
        details = details if isinstance(details, dict) else {}
        if name == "TodoWrite":
            return
        if name in ("TaskCreate", "TaskUpdate"):
            self._task(name, tool["input"], details, output)
            return
        data: Data = {"tool_id": part["tool_use_id"], "ok": ok, "output": output}
        if KINDS.get(name) == "command":
            found = re.match(r"(?:Error: )?Exit code (-?\d+)", output)
            data["exit_code"] = int(found.group(1)) if found else 0 if ok else None
        self.host.emit("tool.finished", data)
        if ok and KINDS.get(name) == "edit" and (paths := _paths(tool["input"])):
            self.host.emit("file.changed", {"path": paths[0], **_counted(details, tool["input"])})
        self.host.status("thinking", "Думает")

    def _task(self, name: str, given: Data, details: Data, output: str) -> None:
        if name == "TaskCreate":
            number = (details.get("task") or {}).get("id") or (re.findall(r"#(\w+)", output) or [str(len(self.tasks))])[
                0
            ]
            self.tasks[str(number)] = {"subject": given.get("subject"), "status": "pending"}
        elif (task := self.tasks.get(str(given.get("taskId")))) is not None:
            if given.get("status") == "deleted":
                del self.tasks[str(given["taskId"])]
            else:
                task |= {k: given[k] for k in ("subject", "status") if given.get(k)}
        self._plan(list(self.tasks.values()))

    def _on_rate_limit_event(self, message: Data) -> None:
        info = message.get("rate_limit_info") or {}
        found = info.get("unifiedWindows") or {}
        if not found and info.get("rateLimitType"):
            found = {info["rateLimitType"]: info}
        for name, window in found.items():
            used = window.get("utilization")
            self.limits[name] = {
                "group_id": "default", "group": None, "window": name,
                "used": min(used, 1.0) if isinstance(used, int | float) and used >= 0 else None,
                "resets_at": _time(window.get("resetsAt")),
            }  # fmt: skip
        if found:
            self.host.emit("limits.changed", {"windows": list(self.limits.values())})
        if info.get("status") == "rejected" and not self.limited:
            self.limited = {"resets_at": _time(info.get("resetsAt"))}

    def _on_control_request(self, message: Data) -> None:
        request_id, request = message["request_id"], message.get("request") or {}
        match request.get("subtype"):
            case "hook_callback":
                # Called for every tool, also for those the settings of the user allow. `ask` brings it to the core.
                name = (request.get("input") or {}).get("tool_name")
                decision = {"hookEventName": "PreToolUse", "permissionDecision": "ask",
                            "permissionDecisionReason": "NEXUS"}  # fmt: skip
                self._reply(request_id, {} if name in HARMLESS else {"hookSpecificOutput": decision})
            case "can_use_tool":
                self._ask(request_id, request)
            case other:
                error = {"request_id": request_id, "subtype": "error", "error": f"NEXUS does not know {other}"}
                self.host.write({"type": "control_response", "response": error})

    def _ask(self, request_id: str, request: Data) -> None:
        name, given = str(request.get("tool_name")), request.get("input") or {}
        self.asked[request_id] = {"input": given}
        kind = KINDS.get(name, "other")
        facts: Data = {"permission_id": request_id, "agent": "claude", "action": kind, "tool": name,
                       "paths": _paths(given), "reason": str(given.get("description") or "")}  # fmt: skip
        if kind == "command":
            facts |= {"command": str(given.get("command") or ""), "shell": "bash" if name == "Bash" else "powershell"}
        if url := given.get("url"):
            facts["url"] = url
        self.host.emit("permission.asked", facts)

    def _on_control_cancel_request(self, message: Data) -> None:
        if self.asked.pop(str(message.get("request_id")), None):
            self.host.emit("permission.gone", {"permission_id": message["request_id"]})

    def _on_result(self, message: Data) -> None:
        self.asked.clear()
        self.block = None
        text = str(message.get("result") or " ".join(map(str, message.get("errors") or [])))
        usage = message.get("usage") or {}
        counted = ("input_tokens", "cache_creation_input_tokens", "output_tokens")
        tokens = sum(usage[name] for name in counted if isinstance(usage.get(name), int)) if usage else None
        if not message.get("is_error"):
            self.host.finish("completed", text, tokens)
        elif self.limited or LIMIT_TEXT.search(text):
            self.host.emit("limit.reached", {"agent": "claude", "resets_at": (self.limited or {}).get("resets_at")})
            self.host.finish("limit", text, tokens)
        else:
            self.host.finish("failed", text or "Claude Code закончил с ошибкой.", tokens)


def _paths(given: Data) -> list[str]:
    return [str(given[name]) for name in ("file_path", "notebook_path", "path") if given.get(name)]


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(str(p.get("text") or f"[{p.get('type')}]") for p in content or [] if isinstance(p, dict))


def _counted(details: Data, given: Data) -> Data:
    lines = [line for hunk in details.get("structuredPatch") or [] for line in hunk.get("lines") or []]
    if not lines and given.get("content") is not None:  # a new file
        return {"added": len(str(given["content"]).splitlines()), "deleted": 0}
    return {"added": sum(x.startswith("+") for x in lines), "deleted": sum(x.startswith("-") for x in lines)}


def _time(seconds: Any) -> str | None:
    try:
        return datetime.fromtimestamp(float(seconds), UTC).isoformat().replace("+00:00", "Z")
    except (TypeError, ValueError, OverflowError, OSError):
        return None
