"""Small, synthetic subsets of Claude stream-json and Codex app-server for Windows tests."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from uuid import UUID, uuid4


def emit(**event):
    line = json.dumps(event, ensure_ascii=False).encode() + b"\n"
    sys.stdout.buffer.write(line)
    sys.stdout.buffer.flush()


def notify(method, **params):
    emit(method=method, params=params)


def child(state):
    # This process deliberately survives its parent, but releases itself on timeout.
    code = """
import os, sys, time
from pathlib import Path
signal = Path(sys.argv[1]) / f"release-{os.getpid()}"
deadline = time.monotonic() + 30
while not signal.exists() and time.monotonic() < deadline:
    time.sleep(0.02)
"""
    p = subprocess.Popen(
        [getattr(sys, "_base_executable", sys.executable), "-I", "-S", "-c", code, str(state)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    emit(type="fixture.child", pid=p.pid)


class Script:
    def __init__(self, agent, args):
        self.claude = agent == "claude"
        self.state = args.state
        self.state.mkdir(parents=True, exist_ok=True)
        settings = json.loads(args.script.read_text(encoding="utf-8-sig"))
        self.steps = iter(settings["steps"])
        self.steer = settings.get("steer", "native")  # what both real programs do (probe-results.md)
        self.unseen = []
        self.limits = settings.get("limits")
        self.later_limits = settings.get("later_limits")
        self.files = settings.get("files", {})
        self.command = settings.get("command", "echo NEXUS_FIXTURE")
        self.active = self.waiting = self.later = None
        self.session = None
        if self.claude:
            self.start(args.resume or args.session_id, bool(args.resume))

    def start(self, sid, resume):
        self.session = str(UUID(sid)) if sid else str(uuid4())
        self.memory = self.state / (self.session + ".json")
        if resume:
            if not sid or not self.memory.is_file():
                raise SystemExit(4)
        else:
            self.memory.touch(exist_ok=False)
        if self.claude:
            emit(type="system", subtype="init", session_id=self.session, apiKeySource="none")

    def finish(self, text, status="completed"):
        if self.claude:
            self.show_unseen()
            subtype = "error_during_execution" if status == "interrupted" else "success"
            emit(
                type="result",
                subtype=subtype,
                session_id=self.session,
                result=text,
                is_error=status != "completed",
                stop_reason=status,
            )
        else:
            if text:
                notify(
                    "item/completed",
                    threadId=self.session,
                    turnId=self.active,
                    item={"type": "agentMessage", "text": text, "id": str(uuid4())},
                )
            turn = {"id": self.active, "status": status}
            if status == "failed":
                turn["error"] = {"codexErrorInfo": "usageLimitExceeded", "message": "Fixture limit"}
            notify("turn/completed", threadId=self.session, turn=turn)
        self.active = self.waiting = None
        if self.later is not None:
            queued, self.later = self.later, None
            self.begin(queued)

    def show_unseen(self):
        """The real program repeats a message when it takes it, which is after the command that runs."""
        for msg in self.unseen:
            emit(type="user", message=msg["message"], uuid=msg.get("uuid"), isReplay=True)
        self.unseen = []

    def ask(self):
        self.waiting = str(uuid4())
        command = self.command
        if self.claude:
            emit(
                type="control_request",
                request_id=self.waiting,
                request={
                    "subtype": "can_use_tool",
                    "tool_name": "Bash",
                    "input": {"command": command},
                    "tool_use_id": self.active,
                },
            )
        else:
            emit(
                method="item/commandExecution/requestApproval",
                id=self.waiting,
                params={
                    "threadId": self.session,
                    "turnId": self.active,
                    "itemId": self.active,
                    "command": command,
                    "cwd": str(Path.cwd()),
                    "reason": "Fixture",
                },
            )

    def answer(self, request_id, decision):
        if self.waiting and self.waiting == request_id and decision in ("allow", "deny"):
            self.finish(f"{decision}|{self.text}")

    def update(self, text):
        if self.steer == "native":
            self.text = text
        elif self.steer == "after_turn":
            self.later = text

    def begin(self, text, request_id=None, uuid=None):
        if self.session is None:
            raise SystemExit(5)
        self.active = str(uuid4())
        self.text = text
        if self.claude:
            emit(type="user", message={"role": "user", "content": text}, uuid=uuid, isReplay=True)
            if self.limits is not None:
                emit(type="rate_limit_event", rate_limit_info=self.limits)
        else:
            turn = {"id": self.active, "status": "inProgress"}
            if request_id is not None:
                emit(id=request_id, result={"turn": turn})
            notify("turn/started", threadId=self.session, turn=turn)

        step = next(self.steps, "echo")
        match step:
            case "proxy":
                url = os.environ["HTTPS_PROXY"]
                if url != os.environ["HTTP_PROXY"] or url != os.environ["ALL_PROXY"] or os.getenv("NO_PROXY"):
                    raise SystemExit(7)
                self.finish(url)
            case "echo":
                self.finish(text)
            case "remember":
                self.memory.write_text(json.dumps(text), encoding="utf-8")
                self.finish("saved")
            case "recall":
                self.finish(json.loads(self.memory.read_text(encoding="utf-8")))
            case "spend":  # Codex only: the limits grow while it works, and it works on
                notify("account/rateLimits/updated", **self.later_limits)
            case "edit":
                # Really changes files, as a command would: without a word about it. None deletes one.
                for path, content in self.files.items():
                    target = Path.cwd() / path
                    if content is None:
                        target.unlink()
                    else:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_text(content, encoding="utf-8", newline="")
                self.finish("edited")
            case "permission":
                self.ask()
            case "hang":
                # Read no further input, even an interrupt.
                import threading

                threading.Event().wait(30)
                raise SystemExit(9)
            case "child":
                child(self.state)
            case "crash":
                os._exit(17)
            case "limit":
                if self.claude:
                    emit(type="rate_limit_event", rate_limit_info={"status": "rejected"})
                self.finish("Fixture limit", "failed")
            case "tool":
                if self.claude:
                    block = {"type": "tool_use", "name": "Bash", "id": "tool", "input": {"command": "echo fixture"}}
                    emit(type="assistant", message={"role": "assistant", "content": [block]})
                    emit(
                        type="user",
                        message={
                            "role": "user",
                            "content": [{"type": "tool_result", "tool_use_id": "tool", "content": "fixture"}],
                        },
                    )
                else:
                    notify(
                        "turn/plan/updated",
                        turnId=self.active,
                        threadId=self.session,
                        plan=[{"step": "Test", "status": "inProgress"}],
                    )
                    item = {
                        "type": "commandExecution",
                        "id": "tool",
                        "command": "echo fixture",
                        "cwd": str(Path.cwd()),
                        "status": "inProgress",
                    }
                    notify("item/started", threadId=self.session, turnId=self.active, item=item)
                    item.update(status="completed", exitCode=0, aggregatedOutput="fixture")
                    notify("item/completed", threadId=self.session, turnId=self.active, item=item)
                self.finish(text)
            case _:
                raise SystemExit(6)

    def claude_input(self, msg):
        match msg["type"]:
            case "user":
                text = msg["message"]["content"]
                if self.active:
                    self.unseen.append(msg)
                    self.update(text)
                else:
                    self.begin(text, uuid=msg.get("uuid"))
            case "control_response":
                reply = msg["response"]
                self.answer(reply["request_id"], reply["response"]["behavior"])
            case "control_request" if msg["request"]["subtype"] == "initialize":
                emit(
                    type="control_response",
                    response={"request_id": msg["request_id"], "subtype": "success", "response": {}},
                )
            case "control_request" if msg["request"]["subtype"] == "interrupt":
                emit(
                    type="control_response",
                    response={"request_id": msg["request_id"], "subtype": "success", "response": {}},
                )
                if self.active:
                    self.finish("", "interrupted")

    def codex_input(self, msg):
        key, params = msg.get("id"), msg.get("params") or {}
        method = msg.get("method")
        if method is None:
            decision = {"accept": "allow", "decline": "deny"}.get(msg["result"]["decision"])
            self.answer(key, decision)
            return
        if method.startswith("turn/") and (not self.session or params.get("threadId") != self.session):
            emit(id=key, error={"code": -32602, "message": "Wrong thread"})
            return
        match method:
            case "initialize":
                emit(id=key, result={"userAgent": "fixture/1"})
            case "initialized":
                pass
            case "account/read":
                emit(id=key, result={"account": {"type": "chatgpt", "planType": "plus"}, "requiresOpenaiAuth": True})
            case "windowsSandbox/readiness":
                emit(id=key, result={"status": "ready"})
            case "thread/start" | "thread/resume":
                self.start(params.get("threadId"), method == "thread/resume")
                emit(id=key, result={"thread": {"id": self.session}, "sandbox": {"type": "workspaceWrite"}})
            case "account/rateLimits/read":
                emit(id=key, result=self.limits or {})
            case "turn/start" if not self.active:
                self.begin(params["input"][0]["text"], key)
            case "turn/steer" if self.active and params.get("expectedTurnId") == self.active:
                if self.steer == "none":
                    emit(id=key, error={"code": -32601, "message": "Unavailable"})
                else:
                    self.update(params["input"][0]["text"])
                    emit(id=key, result={"turnId": self.active})
            case "turn/interrupt" if self.active and params.get("turnId") == self.active:
                emit(id=key, result={})
                self.finish("", "interrupted")
            case _:
                emit(id=key, error={"code": -32602, "message": "Unexpected request"})


def main(agent):
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", action="version", version=f"{agent} fixture/1")
    parser.add_argument("--script", required=True, type=Path)
    parser.add_argument("--state", required=True, type=Path)
    if agent == "claude":
        parser.add_argument("--session-id")
        parser.add_argument("--resume")
        parser.add_argument("-p", action="store_true")
        parser.add_argument("--verbose", action="store_true")
        parser.add_argument("--input-format", choices=["stream-json"])
        parser.add_argument("--output-format", choices=["stream-json"])
        parser.add_argument("--permission-prompts", choices=["host"])
        parser.add_argument("--permission-prompt-tool", choices=["stdio"])
        parser.add_argument("--permission-mode", choices=["manual"])
        parser.add_argument("--strict-mcp-config", action="store_true")
        parser.add_argument("--no-chrome", action="store_true")
        parser.add_argument("--disallowedTools")
        parser.add_argument("--replay-user-messages", action="store_true")
        parser.add_argument("--include-partial-messages", action="store_true")
    else:
        parser.add_argument("mode", choices=["app-server"])
        parser.add_argument("-c", action="append")
        parser.add_argument("--disable", action="append")
    args = parser.parse_args()
    script = Script(agent, args)
    for line in sys.stdin.buffer:
        msg = json.loads(line)
        if script.claude:
            script.claude_input(msg)
        else:
            script.codex_input(msg)
