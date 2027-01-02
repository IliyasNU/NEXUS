"""Where the official programs are, whether the user is signed in, and the environment they get.

Nothing here reads or stores a sign-in: the programs are asked. A `.cmd` from npm is never run, because `cmd.exe`
understands parts of the arguments as commands. Behind it is always a real program.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import winreg
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

BILLING_ENV = frozenset(
    """
ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN ANTHROPIC_BASE_URL CLAUDE_CODE_USE_BEDROCK CLAUDE_CODE_USE_VERTEX
CLAUDE_CODE_USE_FOUNDRY OPENAI_API_KEY OPENAI_BASE_URL CODEX_API_KEY AZURE_OPENAI_API_KEY
GEMINI_API_KEY GOOGLE_API_KEY GOOGLE_GENAI_USE_VERTEXAI GOOGLE_GENAI_USE_ENTERPRISE GOOGLE_APPLICATION_CREDENTIALS
AGY_ADC_AUTH
""".split()
)
"""Any of these can move a program from the subscription to an account that is billed."""
_NOT_OURS = ("CLAUDE_CODE_", "CLAUDECODE", "CLAUDE_AGENT_", "NEXUS2_", "VIRTUAL_ENV", "UV_")
"""What a surrounding session of an agent or our own Python has left. Settings of the user stay."""
_KEEP = {"CLAUDE_CODE_GIT_BASH_PATH"}


@dataclass
class Program:
    """A program and what tests add to it: a script in its place, an address of a local stand-in for the model."""

    command: list[str]
    environment: dict[str, str] = field(default_factory=dict)
    options: list[str] = field(default_factory=list)
    any_account: bool = False


instead: dict[str, Program | None] = {}
"""For tests (`nexus2-service --programs FILE`). Empty in everyday use."""


def use(path: Path) -> None:
    """An agent the file does not name is not there: a test never reaches a real program by accident."""
    instead.update(claude=None, codex=None)
    for agent, entry in json.loads(path.read_text("utf-8")).items():
        instead[agent] = Program(**entry)


def find(agent: str) -> Program | None:
    if agent in instead:
        return instead[agent]
    path = {"claude": _claude, "codex": _codex}[agent]()
    return Program([str(path)]) if path else None


def _on_path(name: str) -> list[Path]:
    folders = [Path(part.strip('"')) for part in os.environ.get("PATH", "").split(os.pathsep) if part.strip('"')]
    return [folder / name for folder in folders if folder.is_absolute() and (folder / name).is_file()]


def _npm_folders() -> list[Path]:
    """Folders with packages that npm has installed for the whole account."""
    folders = [Path(os.environ["APPDATA"], "npm")] if os.environ.get("APPDATA") else []
    folders += [path.parent for name in ("claude.cmd", "codex.cmd") for path in _on_path(name)]
    return [folder / "node_modules" for folder in dict.fromkeys(folders)]


def refresh_path() -> None:
    """A program that was installed a minute ago is in the PATH of Windows, but not yet in ours."""
    known = os.environ.get("PATH", "").split(os.pathsep)
    seen = {os.path.normcase(part.rstrip("\\")) for part in known}
    for root, place in (
        (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
        (winreg.HKEY_CURRENT_USER, "Environment"),
    ):
        with contextlib.suppress(OSError), winreg.OpenKey(root, place) as key:
            value = winreg.ExpandEnvironmentStrings(str(winreg.QueryValueEx(key, "Path")[0]))
            for part in value.split(os.pathsep):
                if part and os.path.normcase(part.rstrip("\\")) not in seen:
                    known.append(part)
                    seen.add(os.path.normcase(part.rstrip("\\")))
    os.environ["PATH"] = os.pathsep.join(known)


def _winget(name: str) -> list[Path]:
    link = Path(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Links", name)
    return [link] if link.is_file() else []


def _claude() -> Path | None:
    usual = Path.home() / ".local" / "bin" / "claude.exe"
    if usual.is_file():
        return usual
    for modules in _npm_folders():
        if found := sorted((modules / "@anthropic-ai").glob("claude-code*/**/claude.exe")):
            return found[0]
    return next(iter([*_winget("claude.exe"), *_on_path("claude.exe")]), None)


def _codex() -> Path | None:
    for modules in _npm_folders():
        package = modules / "@openai" / "codex"
        if found := sorted(package.glob("**/vendor/*windows*/**/codex.exe")):
            return found[0]
    return next(iter([*_winget("codex.exe"), *_on_path("codex.exe")]), None)


def environment(program: Program, run_dir: Path | None = None) -> dict[str, str]:
    """Like the one of the user, without what costs money and what belongs to NEXUS."""
    env = {
        name: value
        for name, value in os.environ.items()
        if name.upper() not in BILLING_ENV and (name.upper() in _KEEP or not name.upper().startswith(_NOT_OURS))
    }
    if sys.prefix != sys.base_prefix:  # a project must use its own Python, not the one NEXUS is developed with
        ours = os.path.normcase(os.path.join(sys.prefix, "Scripts"))
        parts = [part for part in env.get("PATH", "").split(os.pathsep) if os.path.normcase(part).rstrip("\\") != ours]
        env["PATH"] = os.pathsep.join(parts)
    if run_dir:
        # Codex gives its sandbox access to the whole temporary folder before the first command. In the one of the
        # user that takes minutes, and the command seems to hang. An own small one takes no time.
        own = temporary(run_dir)
        own.mkdir(parents=True, exist_ok=True)
        env |= {"TEMP": str(own), "TMP": str(own)}
    return env | program.environment


def temporary(run_dir: Path) -> Path:
    """The temporary folder of one run. The host removes it at the end."""
    return Path(os.environ.get("TEMP") or run_dir, "nexus2", run_dir.name)


def forget_temporary() -> None:
    """Temporary folders of hosts that were killed. Another service may use the others, so only old ones go."""
    for folder in Path(os.environ.get("TEMP") or ".", "nexus2").glob("run_*"):
        with contextlib.suppress(OSError):
            if time.time() - folder.stat().st_mtime > 3 * 86_400:
                shutil.rmtree(folder, ignore_errors=True)


def billing_keys() -> list[str]:
    return sorted(name for name in BILLING_ENV if os.environ.get(name))


async def ask(program: Program, *arguments: str, timeout: float = 20) -> tuple[int, str]:
    """A short call that costs nothing, such as `--version`."""

    def call() -> tuple[int, str]:
        done = subprocess.run(
            [*program.command, *arguments], env=environment(program), stdin=subprocess.DEVNULL, capture_output=True,
            timeout=timeout, creationflags=subprocess.CREATE_NO_WINDOW, check=False,
        )  # fmt: skip
        return done.returncode, (done.stdout + b"\n" + done.stderr).decode("utf-8", "replace").strip()

    try:
        return await asyncio.to_thread(call)
    except (OSError, subprocess.TimeoutExpired) as error:
        return -1, str(error)


def version(text: str) -> str | None:
    found = re.search(r"\d+\.\d+\.\d+[\w.-]*", text)
    return found.group() if found else None


def first_json(text: str) -> dict[str, Any]:
    try:
        value, _ = json.JSONDecoder().raw_decode(text[text.index("{") :])
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}
