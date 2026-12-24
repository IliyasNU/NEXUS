"""Configuration: defaults, then `nexus.toml` in the NEXUS home, then environment variables."""

from __future__ import annotations

import os
import secrets
import tomllib
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

from .util import NexusError, write_atomic

Port = int
Limit = float  # in seconds, 0 for none
Days = float  # 0 for ever


@dataclass(frozen=True)
class Config:
    home: Path
    database_url: str = ""
    host: str = "127.0.0.1"
    port: Port = 8787
    tick_interval: float = 0.5

    max_parallel_runs: int = 3
    """Agent runs at the same time. Verification runs have their own limit."""
    max_parallel_checks: int = 2

    checkpoint_interval: float = 30.0
    """Seconds between automatic checkpoints of a running agent's workspace."""
    run_timeout: Limit = 3600.0
    idle_timeout: Limit = 900.0
    """A run without any output for this long is considered stuck."""
    stop_grace: float = 10.0

    max_failures: int = 4
    """Failed attempts on one task before NEXUS stops and asks a human. Two agents get two each."""
    max_continuations: int = 12

    quota_soft_limit: float = 0.95
    """Reported utilisation above which a pool gets no new work."""
    unknown_reset_backoff: float = 3600.0
    """Wait when a provider reports exhaustion without a reset time."""

    isolation: str = "auto"
    """`bwrap`, `none`, or `auto` (bubblewrap if it works on this machine)."""
    keep_workspaces: bool = False
    keep_logs_days: Days = 90.0
    """After that the raw output of a finished run is deleted. What it did stays in the history."""

    @property
    def db_url(self) -> str:
        return self.database_url or f"sqlite:///{self.home / 'nexus.db'}"

    @property
    def hubs(self) -> Path:
        return self.home / "hubs"

    @property
    def runs(self) -> Path:
        return self.home / "runs"

    @property
    def workspaces(self) -> Path:
        return self.home / "workspaces"

    @property
    def assets(self) -> Path:
        return self.home / "assets"

    @property
    def token_file(self) -> Path:
        return self.home / "token"

    def token(self) -> str:
        """The human's API token, created on first use."""
        if not self.token_file.exists():
            write_atomic(self.token_file, secrets.token_urlsafe(32))
        return self.token_file.read_text(encoding="utf-8").strip()


def load(home: Path | str | None = None, **overrides: Any) -> Config:
    root = Path(home or os.environ.get("NEXUS_HOME") or Path.home() / ".nexus").expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    values: dict[str, Any] = {}
    file = root / "nexus.toml"
    if file.exists():
        try:
            values.update(tomllib.loads(file.read_text(encoding="utf-8")))
        except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
            raise NexusError("{file} is not valid TOML: {error}", file=file, error=error) from error
    types = {f.name: str(f.type).lower() for f in fields(Config) if f.name != "home"}
    if unknown := set(values) - set(types):
        raise NexusError("Unknown settings in {file}: {names}", file=file, names=", ".join(sorted(unknown)))
    for name, kind in types.items():
        if raw := os.environ.get(f"NEXUS_{name.upper()}"):
            values[name] = _convert(raw, kind)
    values.update({k: v for k, v in overrides.items() if v is not None})
    for name, value in values.items():
        if not _fits(value, types[name]):
            raise NexusError("Setting {name} must be {kind}, not {value}", name=name, kind=types[name], value=value)
    config = Config(home=root, **values)
    if config.isolation not in ("auto", "bwrap", "none"):
        raise NexusError("isolation must be auto, bwrap or none")
    for directory in (config.hubs, config.runs, config.workspaces, config.assets):
        directory.mkdir(exist_ok=True, mode=0o700)
    return config


def _convert(raw: str, kind: str) -> Any:
    """What a variable stands for, or the text as it is, which the check of the kinds then refuses."""
    if kind == "bool":
        return {"1": True, "true": True, "yes": True, "0": False, "false": False, "no": False}.get(raw.lower(), raw)
    try:
        return {"port": int, "int": int, "float": float, "limit": float, "days": float}.get(kind, str)(raw)
    except ValueError:
        return raw


def _fits(value: Any, kind: str) -> bool:
    if kind in ("bool", "str"):
        return isinstance(value, {"bool": bool, "str": str}[kind])
    number = isinstance(value, int if kind in ("int", "port") else int | float) and not isinstance(value, bool)
    if kind in ("limit", "days") and value == 0:
        return number
    return number and 0 < value < (65536 if kind == "port" else float("inf"))
