"""The contract between NEXUS and an agent CLI.

An adapter does three things: build the command line, translate output lines into `Event`s,
and report whether the CLI is usable. It never decides what happens to a task.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from ..util import NexusError, clip

# Everything else in the daemon's environment stays out of agent processes.
SAFE_ENV = [
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "LANG",
    "LANGUAGE",
    "TERM",
    "COLORTERM",
    "TMPDIR",
    "TZ",
    "NVM_DIR",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_STATE_HOME",
    "XDG_CACHE_HOME",
    "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
    "WSL_DISTRO_NAME",
    "WSL_INTEROP",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
    "all_proxy",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "NODE_EXTRA_CA_CERTS",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
    "PIP_CERT",
    "GIT_SSL_CAINFO",
]

# Any of these can move a CLI from the subscription to metered billing (ADR 0007).
BILLING_ENV = frozenset(
    [
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "CLAUDE_CODE_USE_BEDROCK",
        "CLAUDE_CODE_USE_VERTEX",
        "CLAUDE_CODE_USE_FOUNDRY",
        "OPENAI_API_KEY",
        "CODEX_API_KEY",
        "AZURE_OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "GOOGLE_GENAI_USE_VERTEXAI",
        "GOOGLE_GENAI_USE_ENTERPRISE",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "AGY_ADC_AUTH",
    ]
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
    status: str = "experimental"  # verified | experimental | simulated | manual
    note: str = ""


@dataclass
class Job:
    """What the engine asks an adapter to run."""

    kind: str  # work | review | plan
    workspace: Path
    run_dir: Path
    prompt: str
    schema: dict[str, Any] | None = None
    commands: list[str] = field(default_factory=list)  # shell command prefixes the agent may use
    billing: str = "subscription"
    budget_usd: float | None = None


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


class Adapter:
    name: ClassVar[str]
    provider: ClassVar[str]
    executable: ClassVar[str] = ""
    capabilities: ClassVar[Capabilities]
    state_paths: ClassVar[tuple[str, ...]] = ()
    """Paths under the home directory the CLI must be able to write, for isolation."""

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

    # -- shared ----------------------------------------------------------------------------

    @property
    def program(self) -> str:
        return str(self.config.get("executable") or self.executable)

    def environment(self, billing: str) -> dict[str, str]:
        env = {k: v for k in SAFE_ENV if (v := os.environ.get(k))}
        env.update({k: v for k, v in os.environ.items() if k.startswith("LC_")})
        env["PATH"] = _path_without_nexus(env.get("PATH", os.defpath))
        wanted = {name: os.environ.get(name) for name in self.config.get("env_passthrough", [])}
        wanted.update(self.config.get("env", {}))
        if billing != "api" and (refused := BILLING_ENV & set(wanted)):
            raise NexusError(
                f"{', '.join(sorted(refused))} would switch this agent to paid API usage. "
                "Use a pool with billing 'api' and authorise an amount for it."
            )
        env.update({k: str(v) for k, v in wanted.items() if v is not None})
        return env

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

    def installed_version(self) -> Probe | None:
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


def _path_without_nexus(path: str) -> str:
    """Projects must use their own Python, not the environment NEXUS happens to run in."""
    own = {str(Path(sys.prefix) / "bin")} if sys.prefix != sys.base_prefix else set()
    return os.pathsep.join(p for p in path.split(os.pathsep) if p and p not in own)


def base_environment() -> dict[str, str]:
    """Environment for checks and setup commands."""
    return Adapter().environment("none")


def fold(signals: dict[str, Any], event: Event, at: str) -> None:
    """Accumulate the decision-relevant events of a run into one small dictionary."""
    match event.kind:
        case "session":
            signals["session"] = event.data.get("id")
        case "message":
            signals["last_message"] = clip(event.text, 4000)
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
            signals["final"] = {"ok": True, "text": clip(event.text, 20000), **event.data}
