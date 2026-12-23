"""Configuration: defaults, then `nexus.toml` in the NEXUS home, then environment variables."""

from __future__ import annotations

import os
import secrets
import tomllib
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

from .util import NexusError, write_atomic


@dataclass(frozen=True)
class Config:
    home: Path
    database_url: str = ""
    host: str = "127.0.0.1"
    port: int = 8787
    tick_interval: float = 0.5

    max_parallel_runs: int = 3
    """Agent runs at the same time. Verification runs have their own limit."""
    max_parallel_checks: int = 2

    checkpoint_interval: float = 30.0
    """Seconds between automatic checkpoints of a running agent's workspace."""
    run_timeout: float = 3600.0
    idle_timeout: float = 900.0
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
        except tomllib.TOMLDecodeError as error:
            raise NexusError("{file} is not valid TOML: {error}", file=file, error=error) from error
    types = {f.name: f.type for f in fields(Config) if f.name != "home"}
    if unknown := set(values) - set(types):
        raise NexusError("Unknown settings in {file}: {names}", file=file, names=", ".join(sorted(unknown)))
    for name, kind in types.items():
        raw = os.environ.get(f"NEXUS_{name.upper()}")
        if raw is not None:
            values[name] = _convert(raw, str(kind))
    values.update({k: v for k, v in overrides.items() if v is not None})
    config = Config(home=root, **values)
    if config.isolation not in ("auto", "bwrap", "none"):
        raise NexusError("isolation must be auto, bwrap or none")
    for directory in (config.hubs, config.runs, config.workspaces, config.assets):
        directory.mkdir(exist_ok=True, mode=0o700)
    return config


def _convert(raw: str, kind: str) -> Any:
    if kind == "bool":
        return raw.lower() in ("1", "true", "yes")
    return {"int": int, "float": float}.get(kind, str)(raw)
