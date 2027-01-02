"""A real service in its own process, killed and started again at will. Agents are the scripted ones."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx

from nexus2.core.faults import EXIT_CODE

ROOT = Path(__file__).parents[2]


def until(condition: Callable[[], Any], what: str, seconds: float = 20) -> Any:
    end = time.monotonic() + seconds
    while not (found := condition()):
        assert time.monotonic() < end, f"waited in vain: {what}"
        time.sleep(0.02)
    return found


def spawn(data: Path, *options: str, **env: str) -> subprocess.Popen[bytes]:
    if built := os.environ.get("NEXUS2_BUILT"):  # the folder of a finished build or installation
        command = [str(Path(built) / "nexus2-service.exe"), "--parent-window", "--data", str(data), *options]
        return subprocess.Popen(command, stdout=subprocess.PIPE, env={**os.environ, **env})
    # The base interpreter itself: python.exe of a venv is only a launcher, and killing it says nothing.
    base = getattr(sys, "_base_executable", sys.executable)
    return subprocess.Popen(
        [base, "-m", "nexus2.core", "--parent-window", "--data", str(data), *options],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        env={**os.environ, "__PYVENV_LAUNCHER__": sys.executable, **env},
    )


def end_all(folder: Path) -> None:
    """Hosts outlive their service, which is the point of them. After a test nothing that names its folder may stay."""
    script = (
        "Get-CimInstance Win32_Process | ? { $_.ProcessId -ne $PID -and $_.CommandLine -and $_.CommandLine.Contains($env:FOLDER) }"
        " | % { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-Command", script], env={**os.environ, "FOLDER": str(folder)}, check=False
    )


class Lab:
    """The service with one window in front of it."""

    def __init__(self, home: Path) -> None:
        self.data = home / "данные"
        self.home = home
        self.process: subprocess.Popen[bytes] | None = None
        self.http: httpx.Client | None = None
        self.hello: dict[str, Any] = {}
        self.deaths = 0
        self.agents = ["--fake"]
        """Or `--programs FILE`: the real adapters and hosts."""

    def start(self, *options: str, **env: str) -> bool:
        """False if the service died before it said anything, as a fault may want."""
        self.process = spawn(self.data, *self.agents, *options, **env)
        assert self.process.stdout
        line = self.process.stdout.readline()
        if not line:
            self.process.wait(10)
            return False
        self.hello = json.loads(line)
        assert "port" in self.hello, self.hello
        self.http = httpx.Client(
            base_url=f"http://127.0.0.1:{self.hello['port']}",
            headers={"Authorization": f"Bearer {self.hello['key']}", "X-User-Key": self.hello["user_key"]},
            timeout=20,
            trust_env=False,
        )
        return True

    def kill(self) -> None:
        if self.http:
            self.http.close()
        if self.process:
            self.process.kill()
            self.process.wait(10)
            assert self.process.stdout
            self.process.stdout.close()

    def revive(self) -> None:
        """Start again after a fault. Any other death is a finding."""
        assert self.process
        assert self.process.wait(10) == EXIT_CODE
        self.deaths += 1
        self.kill()
        assert self.start()

    def call(self, method: str, url: str, status: int = 200, **json_body: Any) -> Any:
        assert self.http
        answer = self.http.request(method, url, **({"json": json_body} if json_body else {}))
        assert answer.status_code == status, answer.text
        return answer.json()

    def chat(self, folder: str = "проект 1", agent: str = "codex") -> str:
        path = self.home / folder
        path.mkdir(parents=True, exist_ok=True)
        project = self.call("POST", "/api/projects", path=str(path))
        self.call("POST", f"/api/projects/{project['id']}/trust")
        return str(self.call("POST", "/api/chats", project_id=project["id"], agent=agent)["id"])

    def say(self, chat: str, text: str, mode: str = "queue", status: int = 200, client_id: str | None = None) -> Any:
        return self.call(
            "POST", f"/api/chats/{chat}/messages", status,
            text=text, mode=mode, client_id=client_id or uuid.uuid4().hex,
        )  # fmt: skip

    def events(self, chat: str) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        before = ""
        while True:
            page = self.call("GET", f"/api/chats/{chat}/events?limit=1000{before}")
            found = page["events"] + found
            if not page["has_more"]:
                return found
            before = f"&before={found[0]['seq']}"

    @contextmanager
    def stream(self, after: int) -> Iterator[Iterator[dict[str, Any]]]:
        assert self.http
        with self.http.stream("GET", f"/api/stream?after={after}") as answer:
            assert answer.status_code == 200
            yield (json.loads(line[6:]) for line in answer.iter_lines() if line.startswith("data: "))

    def state(self, chat: str) -> dict[str, Any]:
        return next(c for c in self.call("GET", "/api/state")["chats"] if c["id"] == chat)

    def messages(self, chat: str) -> dict[str, dict[str, Any]]:
        """The chat as a window would show it: built from the journal alone."""
        shown: dict[str, dict[str, Any]] = {}
        for event in self.events(chat):
            data = event["data"]
            if event["type"] == "message.added":
                assert data["message_id"] not in shown, "a message is in the journal twice"
                shown[data["message_id"]] = {"text": data["text"], "state": None}
            elif event["type"] == "message.state":
                shown[data["message_id"]].update(state=data["state"], how=data.get("how"), reason=data.get("reason"))
        return shown

    def taken(self) -> list[dict[str, Any]]:
        """What the agents really got, over all runs, in order."""
        found = []
        for file in sorted((self.data / "runs").glob("*/fake.jsonl"), key=lambda p: p.stat().st_ctime_ns):
            lines = [json.loads(x) for x in file.read_bytes().split(b"\n")[:-1]]
            found += [x for x in lines if x["kind"] == "message"]
        return found

    def settled(self, chat: str) -> bool:
        return self.state(chat)["state"] == "idle" and not any(
            m["state"] == "queued" for m in self.messages(chat).values()
        )
