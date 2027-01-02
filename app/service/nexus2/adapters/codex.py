"""Codex: `codex app-server`, JSON-RPC over lines. The shapes come from its own `generate-json-schema`."""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import subprocess
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..core.types import Window
from ..host.driver import Data, Host, NotTaken
from . import programs
from .programs import Program

CLIENT = {"name": "nexus2", "title": "NEXUS", "version": "2"}
OFF = ("plugins", "apps", "multi_agent", "computer_use", "browser_use", "in_app_browser")
"""Parts that act outside of the sandbox or start helpers by themselves. Unknown names are ignored by the program."""
PLAN_STATES = {"pending": "pending", "inProgress": "active", "completed": "done"}
WINDOWS = {300: "five_hour", 10080: "seven_day"}
ANSWER = 60.0


def specification(program: Program, cwd: Path, resume: str | None, model: str | None) -> Data:
    folder = str(cwd).lower().replace("'", "''")
    argv = [
        *program.command, "app-server",
        "-c", "notify=[]", "-c", "mcp_servers={}",
        # The user trusts this folder in NEXUS already. Said here, Codex does not write it into its own settings.
        *([] if "'" in folder else ["-c", f"projects={{'{folder}'={{trust_level=\"trusted\"}}}}"]),
        *(part for name in OFF for part in ("--disable", name)), *program.options,
    ]  # fmt: skip
    return {"agent": "codex", "argv": argv, "cwd": str(cwd), "resume": resume, "model": model,
            "any_account": program.any_account}  # fmt: skip


async def signed_in(program: Program) -> bool:
    code, text = await programs.ask(program, "login", "status")
    return code == 0 and "Logged in using ChatGPT" in text.splitlines()


async def limits(program: Program) -> list[Window] | None:
    """The app-server knows them without spending any."""
    answer = await asyncio.to_thread(_call, program, "account/rateLimits/read")
    return [Window(**window) for window in windows(answer)] if answer else None


def _call(program: Program, method: str) -> Data | None:
    calls: list[Data] = [
        {"id": 1, "method": "initialize", "params": {"clientInfo": CLIENT}}, {"method": "initialized"},
        {"id": 2, "method": method},
    ]  # fmt: skip
    with contextlib.suppress(OSError, ValueError, subprocess.SubprocessError):
        process = subprocess.Popen(
            [*program.command, "app-server", "-c", "mcp_servers={}", "--disable", "plugins", *program.options],
            env=programs.environment(program), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW,
        )  # fmt: skip

        timer = threading.Timer(15, process.kill)
        timer.start()
        try:
            assert process.stdin and process.stdout
            process.stdin.write("".join(json.dumps(call) + "\n" for call in calls).encode())
            process.stdin.flush()
            for line in process.stdout:
                answer = json.loads(line)
                if answer.get("id") == 2:
                    return answer.get("result") if isinstance(answer.get("result"), dict) else None
        finally:
            timer.cancel()
            process.kill()
            process.wait()
    return None


def windows(answer: Data) -> list[Data]:
    groups = answer.get("rateLimitsByLimitId") or {}
    if not groups and isinstance(single := answer.get("rateLimits"), dict):
        groups = {single.get("limitId") or "default": single}
    found = []
    for group_id, group in groups.items():
        for slot in ("primary", "secondary"):
            if isinstance(group, dict) and isinstance(window := group.get(slot), dict):
                minutes, used = window.get("windowDurationMins"), window.get("usedPercent")
                found.append({
                    "group_id": group_id, "group": group.get("limitName"),
                    "window": WINDOWS.get(minutes or 0, f"{minutes} min" if minutes else slot),
                    "used": min(used, 100) / 100 if isinstance(used, int | float) and used >= 0 else None,
                    "resets_at": _time(window.get("resetsAt")),
                })  # fmt: skip
    return found


class CodexDriver:
    def __init__(self, host: Host, spec: Data) -> None:
        self.host = host
        self.spec = spec
        self.calls = 0
        self.waiting: dict[int, asyncio.Future[Data]] = {}
        self.tasks: set[asyncio.Task[None]] = set()
        self.thread: str | None = None
        self.turn: str | None = None
        self.turn_known = asyncio.Event()
        self.asked: dict[str, Data] = {}
        self.items: dict[str, Data] = {}
        self.times_asked: dict[str, int] = {}
        self.texts: dict[str, str] = {}
        self.before = 0
        self.total: int | None = None
        self.last_text = ""
        self.limits: dict[tuple[str, str], Data] = {}
        self.error: Data | None = None

    # -- JSON-RPC ----------------------------------------------------------------------------

    async def _call(self, method: str, **params: Any) -> Data:
        self.calls += 1
        answer: asyncio.Future[Data] = asyncio.get_running_loop().create_future()
        self.waiting[self.calls] = answer
        self.host.write({"id": self.calls, "method": method, "params": params})
        return await asyncio.wait_for(answer, ANSWER)

    def _later(self, work: Any) -> None:
        task = asyncio.create_task(work)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    # -- beginning ---------------------------------------------------------------------------

    def start(self) -> None:
        self._later(self._introduce())

    async def _introduce(self) -> None:
        try:
            await self._call("initialize", clientInfo=CLIENT)
            self.host.write({"method": "initialized"})
            account = (await self._call("account/read", refreshToken=False)).get("result", {}).get("account") or {}
            if not self.spec.get("any_account") and account.get("type") != "chatgpt":
                self.host.give_up("Codex вошёл не через подписку ChatGPT. NEXUS его остановил.", "api_key")
                return
            sandbox = (await self._call("windowsSandbox/readiness")).get("result") or {}
            if sandbox.get("status") != "ready":  # setting it up changes Windows: only the user may start that
                self.host.give_up("Песочница Codex не настроена. Откройте сам Codex и включите её там.", "no_sandbox")
                return
            how: Data = {"cwd": self.spec["cwd"], "approvalPolicy": "untrusted", "sandbox": "workspace-write"}
            if self.spec.get("model"):
                how["model"] = self.spec["model"]
            if resume := self.spec.get("resume"):
                answer = await self._call("thread/resume", threadId=resume, **how)
            else:
                answer = await self._call("thread/start", **how)
            if "result" not in answer:
                self.host.give_up(f"Codex не начал разговор: {(answer.get('error') or {}).get('message')}")
                return
            if (answer["result"].get("sandbox") or {}).get("type") != "workspaceWrite":
                self.host.give_up("Codex не включил песочницу. NEXUS его остановил.", "no_sandbox")
                return
            self.thread = answer["result"]["thread"]["id"]
            self.host.named(self.thread)
            self.host.ready()
        except TimeoutError:
            self.host.give_up("Codex запустился, но не отвечает.")

    # -- what the service wants --------------------------------------------------------------

    def _input(self, message_id: str, text: str) -> Data:
        return {"threadId": self.thread, "clientUserMessageId": message_id,
                "input": [{"type": "text", "text": text, "text_elements": []}]}  # fmt: skip

    async def begin(self, message_id: str, text: str) -> None:
        self.turn, self.error, self.last_text = None, None, ""
        self.before = self.total or 0
        self.turn_known.clear()
        self.texts[message_id] = text
        answer = await self._call("turn/start", **self._input(message_id, text))
        if "result" not in answer:
            self.host.finish("failed", str((answer.get("error") or {}).get("message") or "Codex не начал работу."))
            return
        self.turn = answer["result"]["turn"]["id"]
        self.turn_known.set()

    async def steer(self, message_id: str, text: str) -> None:
        await asyncio.wait_for(self.turn_known.wait(), ANSWER)
        self.texts[message_id] = text
        answer = await self._call("turn/steer", expectedTurnId=self.turn, **self._input(message_id, text))
        if "result" not in answer:  # the turn has just ended, or it is one that takes nothing
            raise NotTaken

    def left_over(self, message_ids: list[str]) -> None:
        text = "\n\n".join(self.texts.get(message_id, "") for message_id in message_ids)
        self._later(self.begin(message_ids[-1], text))

    async def interrupt(self) -> None:
        await self.turn_known.wait()
        await self._call("turn/interrupt", threadId=self.thread, turnId=self.turn)

    def answer(self, permission_id: str, allow: bool, note: str) -> None:
        if not (request := self.asked.pop(permission_id, None)):
            return
        self.host.write({"id": request["id"], "result": {"decision": "accept" if allow else "decline"}})
        if note and not allow and self.turn:  # the protocol has no place for a reason
            text = f"Комментарий пользователя к отказу: {note}"
            self._later(self._note(text))

    async def _note(self, text: str) -> None:
        said = {"threadId": self.thread, "input": [{"type": "text", "text": text, "text_elements": []}]}
        await self._call("turn/steer", expectedTurnId=self.turn, **said)

    # -- what the program says ---------------------------------------------------------------

    def on(self, message: Data) -> None:
        method, params = message.get("method"), message.get("params") or {}
        if method is None:
            if (waiting := self.waiting.pop(message.get("id", 0), None)) and not waiting.done():
                waiting.set_result(message)
        elif "id" in message:
            self._asked(message["id"], method, params)
        elif params.get("threadId") in (None, self.thread):
            handler = getattr(self, "_on_" + re.sub(r"\W", "_", method), None)
            if handler:
                handler(params)

    def _asked(self, number: Any, method: str, params: Data) -> None:
        item = self.items.get(str(params.get("itemId")), {})
        facts: Data
        match method:
            case "item/commandExecution/requestApproval":
                raw = str(params.get("command") or item.get("command") or "")
                shell, command = unwrap(raw)
                facts = {"action": "command", "command": command, "shell": shell,
                         "cwd": str(params.get("cwd") or self.spec["cwd"]), "paths": []}  # fmt: skip
                if network := params.get("networkApprovalContext"):
                    facts |= {"action": "web", "url": f"{network.get('protocol')}://{network.get('host')}"}
            case "item/fileChange/requestApproval":
                changes = item.get("changes") or []
                facts = {"action": "edit", "paths": _changed(changes),
                         "deletes": [c["path"] for c in changes if _kind(c) == "delete"]}  # fmt: skip
                if root := params.get("grantRoot"):
                    facts["paths"].append(root)
            case "item/permissions/requestApproval":
                self.host.write({"id": number, "result": {"permissions": {}, "scope": "turn"}})
                return
            case "mcpServer/elicitation/request":
                self.host.write({"id": number, "result": {"action": "decline", "content": None}})
                return
            case "item/tool/requestUserInput":
                self.host.write({"id": number, "result": {"answers": {}}})
                return
            case _:
                self.host.write({"id": number, "error": {"code": -32601, "message": "NEXUS does not offer this"}})
                return
        key = f"{self.turn}-{number}"
        again = self.times_asked[str(params.get("itemId"))] = self.times_asked.get(str(params.get("itemId")), 0) + 1
        reason = str(params.get("reason") or "")
        # A reason or a second request means: the sandbox stands in the way, and this time it would be left out.
        facts |= {"permission_id": key, "agent": "codex", "reason": reason, "unsandboxed": bool(reason) or again > 1}
        self.asked[key] = {"id": number}
        self.host.emit("permission.asked", facts)

    def _on_serverRequest_resolved(self, params: Data) -> None:
        for key, request in list(self.asked.items()):
            if request["id"] == params.get("requestId"):
                del self.asked[key]
                self.host.emit("permission.gone", {"permission_id": key})

    def _on_item_agentMessage_delta(self, params: Data) -> None:
        if params.get("delta"):
            self.host.emit("text.delta", {"block_id": params["itemId"], "text": params["delta"]})

    def _on_item_started(self, params: Data) -> None:
        item = params.get("item") or {}
        self.items[str(item.get("id"))] = item
        if data := _tool(item):
            self.host.emit("tool.started", data)
            if data["kind"] == "command":
                self.host.status("command", "Выполняет команду")
        elif item.get("type") == "reasoning":
            self.host.status("thinking", "Думает")

    def _on_item_completed(self, params: Data) -> None:
        item = params.get("item") or {}
        self.items.pop(str(item.get("id")), None)
        match item.get("type"):
            case "userMessage":
                if item.get("clientId"):
                    self.host.seen(str(item["clientId"]))
            case "agentMessage":
                self.last_text = str(item.get("text") or "")
                self.host.emit("text.done", {"block_id": item["id"], "text": self.last_text})
            case _ if _tool(item):
                data: Data = {"tool_id": item["id"], "ok": item.get("status", "completed") == "completed"}
                if item["type"] == "commandExecution":
                    data |= {"exit_code": item.get("exitCode"), "output": item.get("aggregatedOutput") or ""}
                    data["ok"] = item.get("exitCode") == 0
                self.host.emit("tool.finished", data)
                if item["type"] == "fileChange" and data["ok"]:
                    for change in item.get("changes") or []:
                        self.host.emit("file.changed", {"path": change.get("path"), **_counted(change)})
                self.host.status("thinking", "Думает")

    def _on_turn_plan_updated(self, params: Data) -> None:
        self.host.emit("plan.updated", {"items": [
            {"text": str(step.get("step")), "state": PLAN_STATES.get(str(step.get("status")), "pending")}
            for step in params.get("plan") or []
        ]})  # fmt: skip

    def _on_thread_tokenUsage_updated(self, params: Data) -> None:
        total = (params.get("tokenUsage") or {}).get("total") or {}
        if isinstance(total.get("totalTokens"), int):
            self.total = total["totalTokens"] - (total.get("cachedInputTokens") or 0)

    def _on_account_rateLimits_updated(self, params: Data) -> None:
        for window in windows(params):
            self.limits[window["group_id"], window["window"]] = window
        if self.limits:
            self.host.emit("limits.changed", {"windows": list(self.limits.values())})

    def _on_error(self, params: Data) -> None:
        if params.get("willRetry"):
            self.host.status("network", "Нет ответа от OpenAI, пробует ещё раз")
        else:
            self.error = params.get("error")

    def _on_turn_completed(self, params: Data) -> None:
        turn = params.get("turn") or {}
        self.asked.clear()
        self.turn_known.set()
        tokens = self.total - self.before if self.total is not None else None
        error = turn.get("error") or self.error or {}
        text = str(error.get("message") or "")
        match turn.get("status"):
            case "completed":
                self.host.finish("completed", self.last_text, tokens)
            case "interrupted":
                self.host.finish("stopped" if self.host.stopping else "interrupted", "", tokens)
            case _ if error.get("codexErrorInfo") in ("usageLimitExceeded", "sessionBudgetExceeded"):
                resets = [w["resets_at"] for w in self.limits.values() if w["used"] == 1 and w["resets_at"]]
                self.host.emit("limit.reached", {"agent": "codex", "resets_at": max(resets, default=None)})
                self.host.finish("limit", text, tokens)
            case _:
                self.host.finish("failed", text or "Codex закончил с ошибкой.", tokens)


_POWERSHELL = re.compile(
    r"""^"?[^"]*?\b(powershell|pwsh)(?:\.exe)?"?\s+(?:-NoProfile\s+|-NoLogo\s+)*-Command\s+(.*)$""", re.S | re.I
)
_CMD = re.compile(r"""^"?[^"]*?\bcmd(?:\.exe)?"?\s+(?:/d\s+|/s\s+)*/c\s+(.*)$""", re.S | re.I)


def unwrap(raw: str) -> tuple[str, str]:
    """`powershell.exe -Command '…'`, as Codex starts everything, without its wrapping. Otherwise left alone."""
    for pattern, shell in ((_POWERSHELL, "powershell"), (_CMD, "cmd")):
        if found := pattern.match(raw):
            text = found.group(found.lastindex or 1).strip()
            if len(text) > 1 and text[0] == text[-1] == "'":
                return shell, text[1:-1].replace("'\"'\"'", "'").replace("'\\''", "'")
            if len(text) > 1 and text[0] == text[-1] == '"':
                return shell, re.sub(r'\\(["\\$`])', r"\1", text[1:-1])
            return shell, text
    return "powershell", raw


def _tool(item: Data) -> Data | None:
    match item.get("type"):
        case "commandExecution":
            _, command = unwrap(str(item.get("command") or ""))
            actions = {action.get("type") for action in item.get("commandActions") or []}
            kind = "read" if actions == {"read"} else "search" if actions and actions <= {"search", "listFiles"} else ""
            title = f"Выполняет: {command.strip().splitlines()[0][:120]}" if command.strip() else "Выполняет команду"
            return {"tool_id": item["id"], "kind": kind or "command", "title": title, "command": command, "shell": "powershell",
                    "cwd": item.get("cwd")}  # fmt: skip
        case "fileChange":
            paths = _changed(item.get("changes") or [])
            return {"tool_id": item["id"], "kind": "edit", "title": f"Меняет: {', '.join(paths)[:200]}", "paths": paths}
        case "mcpToolCall":
            name = f"{item.get('server')}/{item.get('tool')}"
            return {"tool_id": item["id"], "kind": "other", "title": f"Использует: {name}"}
        case "webSearch":
            return {"tool_id": item["id"], "kind": "search", "title": f"Ищет: {item.get('query')}"}
    return None


def _kind(change: Data) -> str:
    return str((change.get("kind") or {}).get("type"))


def _changed(changes: list[Data]) -> list[str]:
    moved = [(change.get("kind") or {}).get("move_path") for change in changes]
    return [str(path) for path in [*(change.get("path") for change in changes), *moved] if path]


def _counted(change: Data) -> Data:
    kind, lines = (change.get("kind") or {}).get("type"), str(change.get("diff") or "").splitlines()
    if kind in ("add", "delete") and not any(line.startswith("@@") for line in lines):  # the content, not a diff
        return {"added": len(lines) if kind == "add" else 0, "deleted": len(lines) if kind == "delete" else 0}
    return {"added": sum(x.startswith("+") and not x.startswith("+++") for x in lines),
            "deleted": sum(x.startswith("-") and not x.startswith("---") for x in lines)}  # fmt: skip


def _time(seconds: Any) -> str | None:
    try:
        return datetime.fromtimestamp(float(seconds), UTC).isoformat().replace("+00:00", "Z")
    except (TypeError, ValueError, OverflowError, OSError):
        return None
