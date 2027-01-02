"""Offline Windows experiment. The only launch targets are the two adjacent fixtures."""

import json
import os
import socket
import subprocess
import sys
from contextlib import contextmanager, suppress
from pathlib import Path
from queue import Empty, Queue
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic
from uuid import uuid4

from quota import windows

HERE = Path(__file__).resolve().parent
PROGRAMS = {"claude": HERE / "claude.py", "codex": HERE / "codex.py"}
SAMPLES = {
    "claude": {
        "unifiedWindows": {
            "five_hour": {"utilization": 0.25, "resetsAt": 1800000000},
            "seven_day": {"utilization": None},
        }
    },
    "codex": {
        "rateLimitsByLimitId": {
            "alpha": {
                "limitName": "Alpha",
                "primary": {"usedPercent": 24, "windowDurationMins": 300},
                "secondary": {"usedPercent": 50, "windowDurationMins": 10080},
            },
            "beta": {"limitName": "Beta", "primary": {"usedPercent": 87, "windowDurationMins": 300}},
        }
    },
}


@contextmanager
def offline():
    # Keep the loopback port reserved, but never listen or accept a connection.
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        blocked = dict.fromkeys(("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"), url)
        blocked["NO_PROXY"] = ""
        old = {key: os.getenv(key) for key in blocked}
        try:
            os.environ.update(blocked)
            yield blocked
        finally:
            for key, value in old.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


def environment():
    allowed = {"SYSTEMROOT", "WINDIR", "TEMP", "TMP"}
    return {k: os.environ[k] for k in allowed if k in os.environ}


def read_lines(pipe, queue):
    try:
        for line in pipe:
            queue.put(line)
    finally:
        queue.put(None)


class Client:
    def __init__(self, agent, process):
        self.claude = agent == "claude"
        self.process = process
        self.queue = Queue()
        self.reader = Thread(target=read_lines, args=(process.stdout, self.queue), daemon=True)
        self.reader.start()
        self.observed = []
        self.turn_cursor = 0
        self.session = self.turn = None
        self.serial = 0

    def send(self, **msg):
        self.process.stdin.write(json.dumps(msg, ensure_ascii=False).encode() + b"\n")
        self.process.stdin.flush()

    def until(self, predicate, timeout=5):
        deadline = monotonic() + timeout
        while True:
            try:
                line = self.queue.get(timeout=max(0, deadline - monotonic()))
            except Empty:
                raise TimeoutError("No matching event") from None
            if line is None:
                raise EOFError("Fixture closed stdout")
            event = json.loads(line)
            self.observed.append(event)
            if predicate(event):
                return event

    def rpc(self, method, **params):
        self.serial += 1
        self.send(id=self.serial, method=method, params=params)
        reply = self.until(lambda e: e.get("id") == self.serial)
        if "error" in reply:
            raise ValueError(reply["error"]["code"])
        return reply["result"]

    def connect(self, resume):
        if self.claude:
            init = self.until(lambda e: e.get("subtype") == "init")
            self.session = init["session_id"]
        else:
            self.rpc("initialize", clientInfo={"name": "fixture-probe", "version": "1"})
            self.send(method="initialized")
            result = self.rpc("thread/resume", threadId=resume) if resume else self.rpc("thread/start")
            self.session = result["thread"]["id"]

    def user(self, text, *, steer=False):
        if self.claude:
            self.send(type="user", message={"role": "user", "content": text})
        else:
            params = dict(threadId=self.session, input=[{"type": "text", "text": text}])
            if steer:
                try:
                    self.rpc("turn/steer", expectedTurnId=self.turn, **params)
                except ValueError as error:
                    if error.args != (-32601,):
                        raise
            else:
                self.turn = self.rpc("turn/start", **params)["turn"]["id"]

    def permission(self):
        if self.claude:
            ask = self.until(lambda e: e.get("type") == "control_request")
            return ask["request_id"], ask["request"]["subtype"], ask["request"]["input"]["command"]
        ask = self.until(lambda e: e.get("method") == "item/commandExecution/requestApproval")
        return ask["id"], ask["method"], ask["params"]["command"]

    def deny(self, key):
        if self.claude:
            self.send(
                type="control_response",
                response={
                    "subtype": "success",
                    "request_id": key,
                    "response": {"behavior": "deny", "message": "Fixture refusal"},
                },
            )
        else:
            self.send(id=key, result={"decision": "decline"})

    def finish(self):
        if self.claude:
            result = self.until(lambda e: e.get("type") == "result")
            return result["stop_reason"], result["result"]
        # A queued turn can finish before the response to the next RPC arrives.
        # Include notifications already read by rpc(), once and in wire order.
        start = self.turn_cursor
        while True:
            if self.turn_cursor == len(self.observed):
                self.until(lambda e: True)
            result = self.observed[self.turn_cursor]
            self.turn_cursor += 1
            if result.get("method") == "turn/completed":
                break
        items = [
            e["params"]["item"] for e in self.observed[start : self.turn_cursor] if e.get("method") == "item/completed"
        ]
        text = "".join(i["text"] for i in items if i["type"] == "agentMessage")
        return result["params"]["turn"]["status"], text

    def interrupt(self):
        if self.claude:
            self.send(type="control_request", request_id=str(uuid4()), request={"subtype": "interrupt"})
        else:
            self.rpc("turn/interrupt", threadId=self.session, turnId=self.turn)
        return self.finish()[0]

    def quota(self):
        if self.claude:
            reports = [e["rate_limit_info"] for e in self.observed if e.get("type") == "rate_limit_event"]
            return windows("claude", reports[-1]) if reports else None
        return windows("codex", self.rpc("account/rateLimits/read"))


@contextmanager
def launch(root, agent, steps, *, steer="none", resume=None, limits=None):
    cwd = root / "Мои проекты" / "тест 1"
    cwd.mkdir(parents=True, exist_ok=True)
    state = root / agent
    script = root / "сценарий 1.json"
    script.write_text(json.dumps(dict(steps=steps, steer=steer, limits=limits)), encoding="utf-8")
    cmd = [
        getattr(sys, "_base_executable", sys.executable),
        "-E",
        "-s",
        "-B",
        str(PROGRAMS[agent]),
        "--script",
        str(script),
        "--state",
        str(state),
    ]
    if agent == "claude":
        cmd += [
            "-p",
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--verbose",
            "--permission-prompts",
            "host",
            "--replay-user-messages",
            "--include-partial-messages",
        ]
        cmd += ["--resume", resume] if resume else ["--session-id", str(uuid4())]
    else:
        cmd.append("app-server")
    with (
        offline() as proxy,
        subprocess.Popen(
            cmd,
            cwd=cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            env=environment() | proxy,
            creationflags=subprocess.CREATE_NO_WINDOW,
        ) as process,
    ):
        client = Client(agent, process)
        try:
            client.connect(resume)
            yield client
        finally:
            with suppress(BrokenPipeError):
                process.stdin.close()
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=4)
            client.reader.join(timeout=2)


def steering(client):
    initial = "начало"
    marker = "изменение-" + uuid4().hex
    follow = "проверка-" + uuid4().hex
    client.user(initial)
    key, method, command = client.permission()
    if command != "echo NEXUS_FIXTURE":
        raise ValueError("Wrong approval target")
    client.user(marker, steer=True)
    client.deny(key)
    first = client.finish()
    client.user(follow)
    second = client.finish()
    mode = "none"
    if first == ("completed", "deny|" + marker):
        mode = "native"
    elif first == ("completed", "deny|" + initial):
        if second == ("completed", marker):
            mode = "after_turn"
            second = client.finish()
    else:
        raise ValueError("Unexpected result after refusal")
    return dict(steer=mode, permission=method, continued_after_no=second == ("completed", follow))


def stop_test(client, state):
    import _winapi as win

    client.user("остановка")
    child_pid = client.until(lambda e: e.get("type") == "fixture.child")["pid"]
    # Only wait on the exact child handle. Never terminate a PID supplied by a fixture.
    handle = win.OpenProcess(win.SYNCHRONIZE, False, child_pid)
    try:
        status = client.interrupt()
        alive = client.process.poll() is None
        child_alive = win.WaitForSingleObject(handle, 0) == win.WAIT_TIMEOUT
        client.process.kill()
        client.process.wait(timeout=5)
        orphan = win.WaitForSingleObject(handle, 0) == win.WAIT_TIMEOUT
    finally:
        (state / f"release-{child_pid}").touch()
        try:
            if win.WaitForSingleObject(handle, 5000) != win.WAIT_OBJECT_0:
                raise TimeoutError("Child still running after fixture cleanup")
        finally:
            win.CloseHandle(handle)
    return dict(
        stop=status,
        cli_after_interrupt=alive,
        child_after_interrupt=child_alive,
        child_after_parent_exit=orphan,
        remaining_after_cleanup=0,
    )


def experiment(agent, scenario):
    with TemporaryDirectory(prefix="NEXUS2 тест ") as folder:
        root = Path(folder)
        secret = "память-" + uuid4().hex
        with launch(
            root, agent, ["remember", "permission", "echo", "echo"], steer=scenario, limits=SAMPLES[agent]
        ) as client:
            client.user(secret)
            if client.finish() != ("completed", "saved"):
                raise ValueError("Memory turn failed")
            session = client.session
            report = steering(client)
            report["windows"] = client.quota()
        with launch(root, agent, ["recall", "child"], resume=session) as restarted:
            restarted.user("вспомни")
            report["resumed"] = restarted.session == session and restarted.finish() == ("completed", secret)
            report.update(stop_test(restarted, root / agent))
        return report


if __name__ == "__main__":
    print(
        json.dumps(
            {
                "source": "simulation",
                "agents": {
                    "claude": experiment("claude", "native"),
                    "codex": experiment("codex", "native"),
                },
            },
            indent=2,
        )
    )
