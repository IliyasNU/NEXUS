"""The contract between NEXUS and an agent CLI.

An adapter does three things: build the command line, translate output lines into `Event`s,
and report whether the CLI is usable. It never decides what happens to a task.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar

from ..util import NexusError, clip, parse_iso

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
    "limit": r"(usage|session|weekly|daily|monthly|plan)[\s_-]?limit|usageLimitExceeded"
    r"|hit your [\w -]{1,40}limit|exhausted your|out of (credits|quota)|credit balance"
    r"|quota[\s_-]?(exceeded|exhausted|reached)|insufficient_quota|RESOURCE_EXHAUSTED",
    "auth": r"not (logged|signed) in|(log|sign) ?in again|/login|unauthori[sz]ed|authenticat|\b401\b"
    r"|token (has )?expired|session expired|login required|invalid[_ ]?(api[_ ]?key|token|credentials)",
    "transient": r"overloaded|at capacity|high demand|timed? ?out|connection|stream disconnected|rate limit"
    r"|try again|UNAVAILABLE|DEADLINE_EXCEEDED|too many requests|bad gateway|gateway timeout"
    r"|internal server error|econnreset|econnrefused|\b(429|5\d\d)\b",
}


def classify(message: str) -> Event:
    """Sort an error text. Order matters: "usage limit, try again at 5pm" is a limit, not a hiccup."""
    for kind, pattern in _KINDS.items():
        if re.search(pattern, message, re.IGNORECASE):
            return Event(kind, message)
    return Event("error", message)


_ABSOLUTE_RESET_KEYS = ("resets_at", "reset_at", "reset_time", "resetsAt", "resetAt", "resetTime")
_RELATIVE_RESET_KEYS = (
    "retry_after",
    "retry_after_seconds",
    "retryAfter",
    "reset_in",
    "reset_in_seconds",
    "resetIn",
    "retry_delay",
    "retryDelay",
)
_UNIT_SECONDS = {
    "s": 1.0,
    "sec": 1.0,
    "secs": 1.0,
    "second": 1.0,
    "seconds": 1.0,
    "m": 60.0,
    "min": 60.0,
    "mins": 60.0,
    "minute": 60.0,
    "minutes": 60.0,
    "h": 3600.0,
    "hr": 3600.0,
    "hrs": 3600.0,
    "hour": 3600.0,
    "hours": 3600.0,
}


def _epoch_value(value: Any) -> float | None:
    """Parse an absolute Unix timestamp (seconds or milliseconds) or ISO-8601 date to Unix seconds."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        if not math.isfinite(value) or value <= 0:
            return None
        return float(value) / 1000.0 if value > 1e12 else float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if re.fullmatch(r"\d+(?:\.\d+)?", text):
            return _epoch_value(float(text))
        try:
            moment = parse_iso(text)
        except ValueError:
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        return moment.timestamp()
    return None


def _duration_seconds(value: Any) -> float | None:
    """Parse a relative duration (number of seconds, protobuf dict, or '1h30m' / '120s' string)."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        return float(value) if math.isfinite(value) and value > 0 else None
    if isinstance(value, dict) and "seconds" in value:
        secs = _duration_seconds(value.get("seconds"))
        nanos = value.get("nanos") or 0
        if secs is not None and isinstance(nanos, int | float) and not isinstance(nanos, bool):
            return secs + float(nanos) / 1e9
        return secs
    if isinstance(value, str):
        text = value.strip().lower()
        if not text:
            return None
        if re.fullmatch(r"\d+(?:\.\d+)?", text):
            return _duration_seconds(float(text))
        parts = re.findall(r"(\d+(?:\.\d+)?)\s*(hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b", text)
        if parts and "".join(re.findall(r"[a-z0-9.]+", text)) == "".join(f"{n}{u}" for n, u in parts):
            total = sum(float(n) * _UNIT_SECONDS[u] for n, u in parts)
            return total if total > 0 else None
    return None


def _reset_from_payload(payload: Any, now_ts: float) -> float | None:
    if isinstance(payload, dict):
        for key in _ABSOLUTE_RESET_KEYS:
            if key in payload and (ts := _epoch_value(payload[key])) is not None:
                return ts
        for key in _RELATIVE_RESET_KEYS:
            if key in payload and (secs := _duration_seconds(payload[key])) is not None:
                return now_ts + secs
        for inner in payload.values():
            if isinstance(inner, dict | list) and (ts := _reset_from_payload(inner, now_ts)) is not None:
                return ts
    elif isinstance(payload, list):
        for inner in payload:
            if isinstance(inner, dict | list) and (ts := _reset_from_payload(inner, now_ts)) is not None:
                return ts
    return None


def _reset_from_text(text: str, now_ts: float) -> float | None:
    if not text:
        return None
    if (match := re.search(r"\b(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2}))\b", text)) and (
        ts := _epoch_value(match.group(1))
    ) is not None:
        return ts
    if (
        match := re.search(r"(?:resets?_at|reset_time|resetsAt)\s*[:=]\s*['\"]?(\d{10,13}(?:\.\d+)?)['\"]?", text, re.I)
    ) and (ts := _epoch_value(match.group(1))) is not None:
        return ts
    if match := re.search(
        r"(?:retry[-_ ]?after|reset[-_ ]?in)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*"
        r"(hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)?\b",
        text,
        re.I,
    ):
        unit = (match.group(2) or "s").lower()
        secs = float(match.group(1)) * _UNIT_SECONDS[unit]
        if secs > 0:
            return now_ts + secs
    if (
        match := re.search(
            r"(?:resets?|try again|retry)\s+in\s+"
            r"((?:\d+(?:\.\d+)?\s*(?:hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\s*)+)",
            text,
            re.I,
        )
    ) and (duration := _duration_seconds(match.group(1))) is not None:
        return now_ts + duration
    if match := re.search(r"resets?\s+(\d{1,2})(?::(\d{2}))?\s*([ap]m)\s*\(UTC\)", text, re.I):
        hour, minute, meridiem = int(match.group(1)), int(match.group(2) or 0), match.group(3).lower()
        if 1 <= hour <= 12 and 0 <= minute <= 59:
            hour = (hour % 12) + (12 if meridiem == "pm" else 0)
            current = datetime.fromtimestamp(now_ts, UTC)
            moment = current.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if moment < current - timedelta(minutes=1):
                moment += timedelta(days=1)
            return moment.timestamp()
    return None


def extract_reset_at(payload: Any = None, text: str = "", *, now_ts: float | None = None) -> float | None:
    """Extract a quota reset time as Unix seconds from structured error data or error text."""
    current = time.time() if now_ts is None else now_ts
    if payload is not None and (ts := _reset_from_payload(payload, current)) is not None:
        return ts
    return _reset_from_text(text, current)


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
            existing = signals.get("limit")
            if existing is None:
                signals["limit"] = {"at": at, "message": event.text, **event.data}
            elif not existing.get("resets_at") and event.data.get("resets_at") is not None:
                existing["resets_at"] = event.data["resets_at"]
        case "billing" | "auth" | "transient" | "error":
            signals[event.kind] = clip(event.text, 2000)
        case "final":
            text = event.text or signals.get("last_message", "")
            signals["final"] = {"ok": True, "text": clip(text, 60_000, tail=True), **event.data}
    signals["streaming"] = event.kind == "message" and bool(event.data.get("delta"))
