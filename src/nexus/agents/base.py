"""The contract between NEXUS and an agent CLI.

An adapter does three things: build the command line, translate output lines into `Event`s,
and report whether the CLI is usable. It never decides what happens to a task.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from ..util import NexusError, clip

# Everything else in the daemon's environment stays out of agent processes.
SAFE_ENV = """
PATH HOME USER LOGNAME SHELL LANG LANGUAGE TERM COLORTERM TMPDIR TZ NVM_DIR CLAUDE_CONFIG_DIR CODEX_HOME
XDG_CONFIG_HOME XDG_DATA_HOME XDG_STATE_HOME XDG_CACHE_HOME XDG_RUNTIME_DIR DBUS_SESSION_BUS_ADDRESS
WSL_DISTRO_NAME WSL_INTEROP
HTTP_PROXY HTTPS_PROXY NO_PROXY ALL_PROXY http_proxy https_proxy no_proxy all_proxy
SSL_CERT_FILE SSL_CERT_DIR NODE_EXTRA_CA_CERTS REQUESTS_CA_BUNDLE CURL_CA_BUNDLE PIP_CERT GIT_SSL_CAINFO
""".split()

# Any of these can move a CLI from the subscription to metered billing (ADR 0007).
BILLING_ENV = frozenset(
    """
ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN CLAUDE_CODE_USE_BEDROCK CLAUDE_CODE_USE_VERTEX CLAUDE_CODE_USE_FOUNDRY
OPENAI_API_KEY CODEX_API_KEY AZURE_OPENAI_API_KEY
GEMINI_API_KEY GOOGLE_API_KEY GOOGLE_GENAI_USE_VERTEXAI GOOGLE_GENAI_USE_ENTERPRISE GOOGLE_APPLICATION_CREDENTIALS
AGY_ADC_AUTH
""".split()
)


@dataclass(frozen=True)
class Event:
    """One normalized thing an agent reported.

    Kinds: session, message, tool, tool_result, todo, note - for people and the handoff digest;
    usage, quota, limit, billing, auth, transient, error, final - these drive decisions.
    """

    kind: str
    text: str = ""
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Capabilities:
    """What the integration can do, for display and for refusing impossible requests."""

    automated: bool
    structured_output: bool = False
    usage: bool = False
    quota: bool = False
    cost: bool = False  # reports costs and honours a limit; required for paid API pools
    status: str = "experimental"  # verified | contract-tested | experimental | simulated | manual
    note: str = ""


@dataclass
class Job:
    """What the engine asks an adapter to run."""

    kind: str  # work | review | plan | chat
    workspace: Path
    run_dir: Path
    prompt: str
    schema: dict[str, Any] | None = None
    commands: list[str] = field(default_factory=list)  # shell command prefixes the agent may use
    billing: str = "subscription"
    budget_usd: float | None = None
    isolated: bool = False  # the engine wraps the command in its own sandbox


@dataclass
class Launch:
    argv: list[str]
    env: dict[str, str] = field(default_factory=dict)
    stdin: str | None = None
    stop_signal: str = "SIGTERM"


@dataclass
class Probe:
    status: str  # ready | not_installed | not_signed_in | error
    version: str | None = None
    detail: str = ""


CONFIG: dict[str, Any] = {
    "model": str, "effort": str, "executable": str, "network": bool, "skip_login_check": bool, "behaviour": dict,
    "arguments": list, "env_passthrough": list, "writable": list, "env": dict, "home": str,
}  # fmt: skip


def check_config(config: dict[str, Any]) -> None:
    """The settings of an agent come from the user. A wrong one should not turn up in the middle of a run."""

    def fits(name: str, value: Any) -> bool:
        if not isinstance(value, CONFIG.get(name, ())):
            return False
        parts = value if isinstance(value, list) else [*value, *value.values()] if name == "env" else []
        return all(isinstance(part, str) for part in parts)

    if wrong := sorted(name for name, value in config.items() if not fits(name, value)):
        raise NexusError("Unusable agent settings: {names}", names=", ".join(wrong))


class Adapter:
    name: ClassVar[str]
    title: ClassVar[str]
    provider: ClassVar[str]
    executable: ClassVar[str] = ""
    install_hint: ClassVar[str] = ""
    login_hint: ClassVar[str] = ""
    capabilities: ClassVar[Capabilities]
    usual_paths: ClassVar[tuple[str, ...]] = ()
    """Where the CLI keeps things unless a variable says otherwise. The user's own sessions may still do so."""
    home_variable: ClassVar[str] = ""
    """That variable, if there is one. With it an agent can have a sign-in of its own (`home` in its settings)."""

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        self.config = config or {}

    # -- to implement ----------------------------------------------------------------------

    def launch(self, job: Job) -> Launch:
        raise NotImplementedError

    def parse(self, stream: str, line: str) -> list[Event]:
        raise NotImplementedError

    def probe(self) -> Probe:
        raise NotImplementedError

    def read_quota(self) -> list[dict[str, Any]] | None:
        """Quota windows, if the provider can report them without spending quota."""
        return None

    def state_paths(self) -> list[str]:
        """Where the CLI keeps its sign-in and state. Writable for it, invisible to other agents."""
        return []

    def config_paths(self) -> list[str]:
        """The same, but the CLI may only read these."""
        return []

    def elsewhere(self) -> str | None:
        """The directory that takes the place of the usual one, if there is any."""
        return self.config.get("home") or os.environ.get(self.home_variable) or None

    # -- shared ----------------------------------------------------------------------------

    @property
    def program(self) -> str:
        return str(self.config.get("executable") or self.executable)

    def environment(self, billing: str) -> dict[str, str]:
        env = {k: v for k in SAFE_ENV if (v := os.environ.get(k))}
        env.update({k: v for k, v in os.environ.items() if k.startswith("LC_")})
        env["PATH"] = _clean_path(env.get("PATH", os.defpath))
        if home := self.config.get("home"):
            env[self.home_variable] = home
        wanted = {name: os.environ.get(name) for name in self.config.get("env_passthrough", [])}
        wanted.update(self.config.get("env", {}))
        if billing != "api" and (refused := BILLING_ENV & set(wanted)):
            raise NexusError(
                "{names} would switch this agent to paid API usage. "
                "Use a pool with billing 'api' and authorise an amount for it.",
                names=", ".join(sorted(refused)),
            )
        env.update({k: str(v) for k, v in wanted.items() if v is not None})
        return env

    def sign_in(self) -> int:
        """Let the user sign in, in this terminal. Returns the exit code of the program."""
        command = [self.program, *self.login_hint.split()[1:]]
        return subprocess.run(command, env=self.environment("subscription"), check=False).returncode

    def run_quick(self, *args: str, timeout: float = 20, **options: Any) -> subprocess.CompletedProcess[str]:
        """A short, free call of the CLI, such as `--version`."""
        return subprocess.run(
            [self.program, *args],
            env=self.environment("subscription"),
            stdin=options.pop("stdin", subprocess.DEVNULL),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            **options,
        )

    def plain(self, stream: str, line: str) -> list[Event]:
        """Output that is not an event: worth keeping, but it decides nothing."""
        return [Event("note", line)] if line.strip() else []

    def installed_version(self) -> Probe:
        """A failed probe if the program is missing, otherwise one with the version."""
        if not shutil.which(self.program, path=self.environment("subscription")["PATH"]):
            return Probe("not_installed", detail=f"{self.program} was not found in PATH")
        try:
            out = self.run_quick("--version")
        except (OSError, subprocess.TimeoutExpired) as error:
            return Probe("error", detail=str(error))
        if out.returncode != 0:
            return Probe("error", detail=clip(out.stderr.strip(), 300))
        return Probe("ready", version=out.stdout.strip().splitlines()[0] if out.stdout.strip() else None)


def json_line(line: str) -> dict[str, Any] | None:
    try:
        value = json.loads(line)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


_KINDS = {
    "limit": r"(usage|session|weekly) limit|hit your [\w -]{1,40}limit|exhausted your|out of credits|credit balance"
    r"|quota (exceeded|exhausted|reached)|insufficient_quota|RESOURCE_EXHAUSTED",
    "auth": r"not (logged|signed) in|(log|sign) ?in again|/login|unauthori[sz]ed|authenticat|\b401\b",
    "transient": r"overloaded|at capacity|high demand|timed? ?out|connection|stream disconnected|rate limit"
    r"|try again|UNAVAILABLE|\b(429|5\d\d)\b",
}


def classify(message: str) -> Event:
    """Sort an error text. Order matters: "usage limit, try again at 5pm" is a limit, not a hiccup."""
    for kind, pattern in _KINDS.items():
        if re.search(pattern, message, re.IGNORECASE):
            return Event(kind, message)
    return Event("error", message)


def _clean_path(path: str) -> str:
    """Without the environment NEXUS happens to run in, because projects must use their own Python.

    And without the Windows directories that WSL adds: npm on Windows installs `codex` as a script that is
    found from Linux but cannot work there.
    """
    own = {str(Path(sys.prefix) / "bin")} if sys.prefix != sys.base_prefix else set()
    parts = (p for p in path.split(os.pathsep) if p and p not in own)
    return os.pathsep.join(p for p in parts if not re.match(r"/mnt/[a-z]/", p))


def base_environment() -> dict[str, str]:
    """Environment for checks and setup commands."""
    return Adapter().environment("none")


def fold(signals: dict[str, Any], event: Event, at: str) -> None:
    """Accumulate the decision-relevant events of a run into one small dictionary."""
    match event.kind:
        case "session":
            signals["session"] = event.data.get("id")
        case "message":
            # Some CLIs stream a message in pieces. Any other event in between starts a new one.
            earlier = signals.get("last_message", "") if signals.get("streaming") else ""
            signals["last_message"] = clip(earlier + event.text, 60_000, tail=True)
        case "todo":
            signals["todo"] = event.data.get("items", [])
        case "usage":
            signals["usage"] = {**signals.get("usage", {}), **event.data}
        case "quota":
            signals["quota"] = {"windows": event.data.get("windows", []), "at": at}
        case "limit":
            signals.setdefault("limit", {"at": at, "message": event.text, **event.data})
        case "billing" | "auth" | "transient" | "error":
            signals[event.kind] = clip(event.text, 2000)
        case "final":
            text = event.text or signals.get("last_message", "")
            signals["final"] = {"ok": True, "text": clip(text, 60_000, tail=True), **event.data}
    signals["streaming"] = event.kind == "message" and bool(event.data.get("delta"))
