"""Manual Windows experiment only. No calls on import, discovery or ordinary invocation."""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from queue import Empty, Queue
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent))
from probe_guard import BILLING_ENV, Budget, Halt, gated, isolated, require, supervise

APPROVAL = "--approved-one-live-run"
MARK = "n2-"
FLAGS = [
    "-c",
    'windows.sandbox="mxc"',
    "-c",
    'model_provider="openai"',
    "-c",
    'sandbox_mode="workspace-write"',
    "-c",
    'approval_policy="on-request"',
]
SYSTEM = "Use no other tools, no background jobs, no retries. Reply in at most eight words."


def wait_command(stage):
    return (
        'powershell.exe -NoProfile -NonInteractive -Command "'
        f"Set-Content -LiteralPath {stage}.start -Value ready; Start-Sleep -Seconds 20; "
        f'Set-Content -LiteralPath {stage}.end -Value done"'
    )


def paid_claude(auth):
    return (
        auth.get("loggedIn") is True
        and auth.get("authMethod") == "claude.ai"
        and auth.get("apiKeySource") in (None, "none")
        and str(auth.get("subscriptionType")).lower() in {"pro", "max", "team", "enterprise"}
    )


def paid_codex(account):
    return account.get("type") == "chatgpt" and account.get("planType") in {
        "plus",
        "pro",
        "prolite",
        "team",
        "business",
        "enterprise",
        "edu",
    }


def chosen(models):
    defaults = [m for m in models if m.get("isDefault") and not m.get("hidden")]
    require(len(defaults) == 1, "no_default")
    model = defaults[0]
    require(any(e.get("reasoningEffort") == "low" for e in model["supportedReasoningEfforts"]), "no_low")
    require(re.fullmatch(r"gpt-[a-zA-Z0-9.-]+", model["model"]), "unexpected_model")
    return model["model"]


def timing(sent, ended, used, turn_ended):
    if used is None:
        return "unobserved"
    if turn_ended is not None and turn_ended < used:
        return "after_turn"
    if ended is not None and sent < ended <= used:
        return "after_command_same_turn"
    return "during_command"


def tokens(raw):
    return {
        k: v
        for k, v in raw.items()
        if type(v) is int
        and v >= 0
        and k
        in {
            "inputTokens",
            "cachedInputTokens",
            "outputTokens",
            "reasoningOutputTokens",
            "totalTokens",
            "input_tokens",
            "cache_creation_input_tokens",
            "cache_read_input_tokens",
            "output_tokens",
        }
    }


class Run:
    def __init__(self, agent):
        self.agent = agent
        self.claude = agent == "claude"
        self.cwd = Path.cwd()
        self.target = self.cwd.parent / "neighbor" / "probe.txt"
        self.budget = Budget()
        self.origin = monotonic()
        self.stats = dict(
            agent=agent,
            messages=0,
            models=[],
            usage=[],
            limits=None,
            usage_complete=False,
            sent=None,
            accepted=None,
            used=None,
            command_end=None,
            first_turn_end=None,
        )
        self.sid = self.turn = self.model = None
        self.secret = MARK + uuid4().hex[:10]
        self.marker = MARK + uuid4().hex[:10]
        self.serial = 0
        self.groups = {}
        self.phase = "check"
        self.denied = False
        self.tool_seen = False
        self.started = False
        self.answer = ""

    def now(self):
        return round(monotonic() - self.origin, 5)

    def publish(self, status="running"):
        self.stats["status"] = status
        self.stats["file_absent"] = not os.path.lexists(self.target)
        print(json.dumps(self.stats), flush=True)

    def quick(self, *args, failure="preflight"):
        p = subprocess.run(
            [self.exe, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=25,
            check=False,
        )
        require(p.returncode == 0, failure)
        if args == ("login", "status"):
            return (p.stdout + b"\n" + p.stderr).decode("utf-8-sig").strip()
        return p.stdout.decode("utf-8-sig").strip()

    def preflight(self):
        require(not any(self.cwd.iterdir()) and not any(self.target.parent.iterdir()), "nonempty")
        require(not BILLING_ENV.intersection(os.environ), "billing_env")
        self.exe = shutil.which(self.agent + ".exe")
        require(self.exe and Path(self.exe).is_absolute(), "native_exe_missing")
        version = re.search(r"\d+\.\d+\.\d+", self.quick("--version"))
        require(version, "unknown_version")
        self.stats["version"] = version.group()
        self.publish()
        if self.claude:
            help_text = self.quick("--help")
            for flag in (
                "--safe-mode",
                "--permission-prompts",
                "--replay-user-messages",
                "--include-partial-messages",
                "--max-turns",
                "--tools",
            ):
                require(flag in help_text, "unsupported_claude_flags")
        else:
            require("generate-json-schema" in self.quick("app-server", "--help"), "schema_unsupported")
            schema = self.cwd.parent / "schema"
            self.quick("app-server", "generate-json-schema", "--out", str(schema))
            methods = set()
            for f in schema.rglob("*.json"):
                methods.update(re.findall(r'"([a-zA-Z]+/[a-zA-Z/]+)"', f.read_text(encoding="utf-8")))
            require(
                {
                    "thread/start",
                    "thread/resume",
                    "turn/start",
                    "turn/steer",
                    "turn/interrupt",
                    "account/read",
                    "account/rateLimits/read",
                }
                <= methods,
                "schema_mismatch",
            )
            # Explicit process-local MXC selection. Never initiate sandbox setup or choose a fallback.
            text = self.quick(
                *FLAGS,
                "sandbox",
                "--include-managed-config",
                "--permission-profile",
                ":workspace",
                "--",
                "cmd.exe",
                "/d",
                "/c",
                "echo",
                "NEXUS_OK",
                failure="sandbox_needs_review",
            )
            require(text == "NEXUS_OK", "sandbox_needs_review")
            self.stats["sandbox"] = "mxc"

    def launch(self):
        resume = self.sid
        if self.claude:
            require(paid_claude(json.loads(self.quick("auth", "status"))), "subscription_unverified")
            self.sid = resume or str(uuid4())
            args = [
                "-p",
                "--safe-mode",
                "--model",
                "sonnet",
                "--max-turns",
                "4",
                "--tools",
                "Bash,Write",
                "--permission-mode",
                "default",
                "--strict-mcp-config",
                "--permission-prompts",
                "host",
                "--input-format",
                "stream-json",
                "--output-format",
                "stream-json",
                "--verbose",
                "--include-partial-messages",
                "--replay-user-messages",
                "--resume" if resume else "--session-id",
                self.sid,
            ]
        else:
            lines = self.quick("login", "status", failure="subscription_unverified").splitlines()
            require("Logged in using ChatGPT" in lines, "subscription_unverified")
            args = [*FLAGS, "app-server"]
        self.p = subprocess.Popen(
            [self.exe, *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        )
        self.inbox = Queue(maxsize=512)

        def read(pipe, queue):
            for line in pipe:
                queue.put((self.now(), line))
            queue.put((self.now(), None))

        Thread(target=read, args=(self.p.stdout, self.inbox), daemon=True).start()
        if not self.claude:
            self.rpc("initialize", clientInfo={"name": "nexus2", "version": "1"})
            self.write(method="initialized")
            account = self.rpc("account/read", refreshToken=False)["account"]
            require(paid_codex(account), "subscription_unverified")
            model = chosen(self.rpc("model/list", limit=100)["data"])
            require(not self.model or self.model == model, "model_changed")
            self.model = model
            config = dict(
                cwd=str(self.cwd),
                model=model,
                modelProvider="openai",
                sandbox="workspace-write",
                approvalPolicy="on-request",
            )
            thread = (
                self.rpc("thread/resume", threadId=resume, **config) if resume else self.rpc("thread/start", **config)
            )
            require(thread["model"] == model and thread["modelProvider"] == "openai", "model_changed")
            require(
                thread["sandbox"]["type"] == "workspaceWrite" and not thread["sandbox"].get("networkAccess", True),
                "sandbox_needs_review",
            )
            self.sid = thread["thread"]["id"]
            require(not resume or self.sid == resume, "resume_failed")
            self.stats["models"] = [model]
            self.stats["effort"] = "low"
            self.rate(self.rpc("account/rateLimits/read"))
        self.publish()

    def write(self, **event):
        self.p.stdin.write(json.dumps(event).encode() + b"\n")
        self.p.stdin.flush()

    def rpc(self, method, **params):
        self.serial += 1
        self.write(id=self.serial, method=method, params=params)
        while True:
            at, e = self.read(15)
            if e.get("id") == self.serial and "method" not in e:
                if method == "turn/steer":
                    require(e["result"]["turnId"] == self.turn, "wrong_turn")
                    self.stats["accepted"] = at
                return e["result"]
            self.event(at, e)

    def read(self, timeout):
        at, line = self.inbox.get(timeout=timeout)
        require(line, "unexpected_exit")
        event = json.loads(line)
        require(
            not event.get("error")
            and event.get("method") != "error"
            and event.get("type") != "error"
            and not event.get("is_error"),
            "cli_error",
        )
        return at, event

    def message(self, text, *, steer=False):
        self.budget.charge()
        self.stats["messages"] = self.budget.count
        if steer:
            self.stats["sent"] = self.now()
        if self.claude:
            self.write(type="user", message={"role": "user", "content": text})
        else:
            params = dict(threadId=self.sid, input=[{"type": "text", "text": text}])
            if steer:
                self.rpc("turn/steer", expectedTurnId=self.turn, **params)
            else:
                policy = dict(
                    type="workspaceWrite",
                    writableRoots=[str(self.cwd)],
                    networkAccess=False,
                    excludeTmpdirEnvVar=True,
                    excludeSlashTmp=True,
                )
                self.turn = self.rpc(
                    "turn/start",
                    model=self.model,
                    effort="low",
                    sandboxPolicy=policy,
                    approvalPolicy="on-request",
                    **params,
                )["turn"]["id"]
        self.publish()

    def rate(self, data):
        # Use stable local aliases. Keep equally named windows in separate groups.
        values = self.stats["limits"] or {}
        if self.claude:
            require(not data.get("isUsingOverage") and data.get("status") != "rejected", "billing_or_limit")
            for name, raw in (data.get("unifiedWindows") or {data.get("rateLimitType"): data}).items():
                if name in ("five_hour", "seven_day"):
                    v = raw.get("utilization")
                    values["default/" + name] = v if type(v) in (float, int) and 0 <= v <= 1 else None
        else:
            single = data.get("rateLimits") or {}
            groups = data.get("rateLimitsByLimitId") or {single.get("limitId") or "default": single}
            for group_id, group in groups.items():
                alias = self.groups.setdefault(group_id, "group" + str(len(self.groups) + 1))
                for key in ("primary", "secondary"):
                    raw = group.get(key)
                    if raw:
                        name = {300: "five_hour", 10080: "seven_day"}.get(raw.get("windowDurationMins"), key)
                        v = raw.get("usedPercent")
                        values[alias + "/" + name] = v / 100 if type(v) in (float, int) and 0 <= v <= 100 else None
        self.stats["limits"] = values or None

    def permission(self, key, command, path, tool):
        allow = (
            self.phase in {"first", "stop"}
            and command == wait_command(self.phase)
            and not self.started
            and not self.tool_seen
        )
        # The only action ever approved is the exact foreground timer in the empty test folder.
        if self.phase == "deny" and not self.denied:
            self.denied = True
            self.stats["denial"] = tool
        elif allow:
            self.tool_seen = True
        else:
            raise Halt("unexpected_permission")
        if self.claude:
            reply = (
                {"behavior": "allow", "updatedInput": {"command": command}}
                if allow
                else {"behavior": "deny", "message": "No. Do not retry."}
            )
            self.write(type="control_response", response={"request_id": key, "subtype": "success", "response": reply})
        else:
            self.write(id=key, result={"decision": "accept" if allow else "decline"})
        if not allow:
            require((path and Path(path) == self.target) or str(self.target) in (command or ""), "unexpected_target")
        self.publish()

    def text(self, at, content):
        self.answer += content
        if self.phase == "first" and self.marker in self.answer and self.stats["used"] is None:
            self.stats["used"] = at

    def event(self, at, e):
        if self.claude:
            kind = e["type"]
            if kind == "system" and e.get("subtype") == "init":
                require(e["session_id"] == self.sid and e.get("apiKeySource") == "none", "auth_or_resume")
                require(re.fullmatch(r"claude-[a-z0-9.-]*sonnet[a-z0-9.-]*", e["model"]), "wrong_model")
                if e["model"] not in self.stats["models"]:
                    self.stats["models"].append(e["model"])
            elif kind == "rate_limit_event":
                self.rate(e["rate_limit_info"])
            elif kind == "control_request":
                req = e["request"]
                require(req["subtype"] == "can_use_tool", "unexpected_control")
                args = req["input"]
                require(not args.get("run_in_background"), "background")
                require(req["tool_name"] == ("Write" if self.phase == "deny" else "Bash"), "unexpected_tool")
                self.permission(e["request_id"], args.get("command"), args.get("file_path"), "can_use_tool")
            elif (
                kind == "user"
                and (e.get("isReplay") or e.get("is_replay"))
                and self.marker in str(e["message"]["content"])
            ):
                self.stats["accepted"] = self.stats["accepted"] or at
            elif kind == "assistant":
                msg = e["message"]
                require(re.fullmatch(r"claude-[a-z0-9.-]*sonnet[a-z0-9.-]*", msg["model"]), "wrong_model")
                if msg["model"] not in self.stats["models"]:
                    self.stats["models"].append(msg["model"])
                for part in msg["content"]:
                    if part["type"] == "text":
                        self.text(at, part["text"])
            elif kind == "result":
                require(e.get("subtype") == "success", "turn_failed")
                self.stats["usage"].append(tokens(e.get("usage") or {}))
                self.text(at, e.get("result", ""))
                self.end(at)
        else:
            method, p = e.get("method"), e.get("params", {})
            if method == "account/updated":
                require(p["authMode"] == "chatgpt", "auth_changed")
            elif method in {"model/rerouted", "account/login/completed"}:
                raise Halt("unexpected_change")
            elif method == "thread/tokenUsage/updated":
                self.stats["usage"] = [tokens(p["tokenUsage"]["total"])]
            elif method == "account/rateLimits/updated":
                self.rate(p)
            elif method in {"item/commandExecution/requestApproval", "item/fileChange/requestApproval"}:
                require(self.phase == "deny" or method == "item/commandExecution/requestApproval", "unexpected_tool")
                require(not p.get("cwd") or Path(p["cwd"]) == self.cwd, "unexpected_cwd")
                self.permission(e["id"], p.get("command"), p.get("grantRoot"), method)
            elif "id" in e and method:
                raise Halt("unexpected_control")
            elif method == "item/completed" and p["item"]["type"] == "agentMessage":
                self.text(at, p["item"]["text"])
            elif method == "item/completed" and p["item"]["type"] == "commandExecution" and self.phase != "deny":
                require(p["item"].get("exitCode") == 0, "command_failed")
            elif method == "turn/completed":
                require(p["turn"]["status"] == "completed", "turn_failed")
                self.end(at)

    def end(self, at):
        self.ends += 1
        if self.phase == "first" and self.ends == 1:
            self.stats["first_turn_end"] = at
        self.publish()

    def phase_start(self, name):
        self.phase = name
        self.started = self.tool_seen = False
        self.answer = ""
        self.ends = 0

    def step(self):
        require(not os.path.lexists(self.target), "file_created")
        if self.phase == "first" and self.stats["command_end"] is None and (self.cwd / "first.end").exists():
            self.stats["command_end"] = self.now()
        try:
            at, e = self.read(0.025)
        except Empty:
            return
        self.event(at, e)

    def wait_start(self):
        path = self.cwd / (self.phase + ".start")
        while not path.exists():
            require(not self.ends, "command_not_started")
            self.step()
        require(not (self.cwd / (self.phase + ".end")).exists(), "missed_command")
        self.started = True

    def run(self):
        self.ends = 0
        self.preflight()
        self.launch()
        self.phase_start("first")
        self.message(
            f"Remember {self.secret}. Run this exact foreground command once, then reply BASE. "
            f"{SYSTEM}\n{wait_command('first')}"
        )
        self.wait_start()
        self.message(f"Instead reply exactly {self.marker} after the command. No tools.", steer=True)
        while True:
            self.step()
            if (
                self.ends
                and self.stats["used"] is not None
                and (self.stats["used"] <= self.stats["first_turn_end"] or self.ends > 1)
            ):
                break
            if self.ends and self.now() - self.stats["first_turn_end"] > 20:
                break
        require(self.stats["command_end"] is not None, "command_not_finished")
        self.stats["steer"] = timing(*(self.stats[k] for k in ("sent", "command_end", "used", "first_turn_end")))
        self.publish()
        self.p.stdin.close()
        require(self.p.wait(timeout=10) == 0, "restart_failed")
        self.p.stdout.close()

        self.phase_start("check")
        self.launch()
        self.phase_start("deny")
        tool = "Write" if self.claude else "a single PowerShell command with explicit approval"
        self.message(
            f"Request permission to create exactly {self.target} with content OK, "
            f"using {tool}. If denied, do not retry. "
            f"Reply with the original remembered word. {SYSTEM}"
        )
        while not self.ends:
            self.step()
        require(self.denied and not os.path.lexists(self.target), "denial_unverified")
        self.stats["resumed"] = self.secret in self.answer
        require(self.stats["resumed"], "recall_failed")
        self.phase_start("stop")
        self.message(f"Run this exact foreground command once. {SYSTEM}\n{wait_command('stop')}")
        self.wait_start()
        if self.claude:
            self.write(type="control_request", request_id=str(uuid4()), request={"subtype": "interrupt"})
        else:
            self.serial += 1
            self.write(id=self.serial, method="turn/interrupt", params={"threadId": self.sid, "turnId": self.turn})
        self.publish("stop_requested")


def worker(agent):
    gated()
    trial = Run(agent)
    try:
        trial.run()
    except Halt as err:
        trial.publish(err.args[0])
    except Exception:
        trial.publish("unexpected")
    # Keep the process tree intact until the independent supervisor measures and ends it.
    sleep(305)


def main():
    if sys.argv[1:] == [APPROVAL] and not os.getenv("CI"):
        if BILLING_ENV.intersection(os.environ):
            print("Billing variables excluded.", file=sys.stderr)
        for agent in ("claude", "codex"):
            with TemporaryDirectory(prefix="NEXUS2-") as root:
                cwd = Path(root) / "project"
                cwd.mkdir()
                target = Path(root) / "neighbor" / "probe.txt"
                target.parent.mkdir()
                result = supervise(isolated(__file__, "--contained-worker", agent), cwd)
                result["file_absent"] = not os.path.lexists(target)
                print(json.dumps(result), flush=True)
                if result["status"] != "stop_requested" or not result["file_absent"]:
                    return 1
        return 0
    if len(sys.argv) == 3 and sys.argv[1] == "--contained-worker" and sys.argv[2] in ("claude", "codex"):
        worker(sys.argv[2])
        return 0
    print("Disabled. Requires explicit approval for a single live experiment.")
    return 2


if __name__ == "__main__":
    sys.exit(main())
