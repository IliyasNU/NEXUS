"""The installed Claude Code and Codex behind our host, with a local stand-in for the model and a closed network.

Nothing here can spend anything: the programs get an invented sign-in, an own empty home, and every way to the network
leads to a port where nobody listens.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import pytest

from core_lab import end_all

from nexus2 import adapters
from nexus2.adapters import programs
from nexus2.adapters.programs import Program
from nexus2.core.types import AdapterEvent
from nexus2.core.util import new_id

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "fake"))
from models import FakeModels

CLOSED = "http://127.0.0.1:9"
NO_NETWORK = {"HTTP_PROXY": CLOSED, "HTTPS_PROXY": CLOSED, "ALL_PROXY": CLOSED, "NO_PROXY": "127.0.0.1,localhost"}
SHELL = {"claude": "Bash", "codex": "exec_command"}
installed = {name: programs.find(name) for name in ("claude", "codex")}
both = [pytest.param(n, marks=pytest.mark.skipif(not installed[n], reason=f"{n} is not installed")) for n in installed]


def stand_in(agent: str, url: str, home: Path) -> Program:
    """The real program, talking to `url`."""
    real = installed[agent]
    assert real
    home.mkdir(parents=True, exist_ok=True)
    if agent == "claude":
        env = {
            "ANTHROPIC_BASE_URL": url,
            "CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-fake",
            "CLAUDE_CONFIG_DIR": str(home),
        }
        return Program(real.command, NO_NETWORK | env, any_account=True)
    provider = f'{{name="fake",base_url="{url}/v1",wire_api="responses",request_max_retries=0,stream_max_retries=0}}'
    options = ["-c", f"model_providers.fake={provider}", "-c", 'model_provider="fake"', "-c", 'model="fake-model"']
    options += [
        "-c",
        'windows.sandbox="unelevated"',
    ]  # needs no setup of Windows; the user's own sandbox is not touched
    return Program(real.command, NO_NETWORK | {"CODEX_HOME": str(home)}, options, any_account=True)


def run(agent: str, command: str, **more: Any) -> dict[str, Any]:
    """A step of the script: the model wants this command."""
    given = {"command": command} if agent == "claude" else {"cmd": command}
    return {"tool": SHELL[agent], "input": given, **more}


class Talk:
    """One conversation with one real program."""

    def __init__(self, agent: str, script: list[dict[str, Any]], root: Path) -> None:
        self.agent = agent
        self.models = FakeModels(script)
        self.project = root / "Мои проекты" / "тест 1"
        self.project.mkdir(parents=True)
        self.root = root
        self.seen: list[AdapterEvent] = []
        self.allow = True
        self.session: Any = None

    async def __aenter__(self) -> Talk:
        self.models.__enter__()
        programs.instead[self.agent] = stand_in(self.agent, self.models.url, self.root / "home")
        await self.open()
        return self

    async def open(self, resume: str | None = None) -> None:
        self.run_dir = self.root / "runs" / new_id("run")
        self.session = await adapters.open(self.agent, self.project, self.run_dir, resume=resume)
        self.follow()

    def follow(self) -> None:
        self.reader = asyncio.create_task(self._read(self.session, self.seen[-1].n if self.seen else 0))

    async def _read(self, session: Any, after: int) -> None:
        async for event in session.events(after):
            self.seen.append(event)
            if event.type == "permission.asked" and self.allow is not None:
                await session.answer(event.data["permission_id"], self.allow)

    async def __aexit__(self, *_: Any) -> None:
        await self.session.close()
        await asyncio.wait_for(self.reader, 10)
        programs.instead.pop(self.agent)
        self.models.__exit__()

    async def say(self, text: str, mode: str = "queue") -> tuple[str, str]:
        message_id, turn_id = new_id("msg"), new_id("trn")
        await self.session.send(text, mode, message_id=message_id, turn_id=turn_id)
        return message_id, turn_id

    async def until(self, type: str, count: int = 1, timeout: float = 30, **data: Any) -> AdapterEvent:
        """The event number `count` of this kind."""
        async with asyncio.timeout(timeout):
            while True:
                found = [
                    e
                    for e in self.seen
                    if e.type == type and all(str(v) in str(e.data.get(k)) for k, v in data.items())
                ]
                if len(found) >= count:
                    return found[count - 1]
                await asyncio.sleep(0.02)

    def types(self) -> list[str]:
        return [event.type for event in self.seen if event.type not in ("text.delta", "turn.status", "limits.changed")]

    def requests(self) -> list[dict[str, Any]]:
        """What the model got, without side requests such as titles."""
        return [
            body
            for path, body in self.models.requests
            if path.endswith(("/messages", "/responses")) and body.get("tools")
        ]


def processes(pattern: str) -> list[int]:
    """Numbers of the processes whose command line contains `pattern`."""
    script = f"Get-CimInstance Win32_Process -Filter \"CommandLine like '%{pattern}%'\" | ? {{ $_.ProcessId -ne $PID }} | % {{ $_.ProcessId }}"
    done = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True, check=True)
    own = {os.getpid()}
    return [int(line) for line in done.stdout.split() if int(line) not in own]


def temporary() -> Path:
    """Not below the temporary folder of pytest: its access rules are too narrow for the sandbox of Codex."""
    base = Path(os.environ.get("NEXUS2_TEST_ROOT") or tempfile.gettempdir())
    base.mkdir(parents=True, exist_ok=True)
    return Path(os.path.realpath(tempfile.mkdtemp(prefix="nexus2-", dir=base)))


def remove(folder: Path) -> None:
    end_all(folder)
    for _ in range(20):
        shutil.rmtree(folder, ignore_errors=True)
        if not folder.exists():
            return
        time.sleep(0.1)
