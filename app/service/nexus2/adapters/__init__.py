"""The programs of the agents, as the core sees them (docs/nexus-2/contract.md, "Adapters")."""

from __future__ import annotations

import shutil
from pathlib import Path

from ..core.types import Probe, Session, Window
from . import claude, codex, programs
from .session import find_again, start

_AGENTS = {"claude": claude, "codex": codex}


async def open(  # the name is in the contract
    agent: str, cwd: Path, run_dir: Path, *, resume: str | None = None, model: str | None = None
) -> Session:
    if not (program := programs.find(agent)):
        raise RuntimeError("программа агента не найдена")
    run_dir.mkdir(parents=True, exist_ok=True)
    spec = _AGENTS[agent].specification(program, cwd, resume, model) | {"temp": str(programs.temporary(run_dir))}
    return await start(spec, run_dir, programs.environment(program, run_dir))


async def reattach(run_dir: Path) -> Session | None:
    return await find_again(run_dir)


async def probe(agent: str) -> Probe:
    programs.refresh_path()
    missing = [] if shutil.which("git") else ["git"]
    if not (program := programs.find(agent)):
        return Probe(installed=False, missing=[agent, *missing])
    code, text = await programs.ask(program, "--version")
    if code:
        return Probe(installed=False, missing=[agent, *missing])
    signed_in = program.any_account or await _AGENTS[agent].signed_in(program)
    if not signed_in:
        missing = [f"{agent}_login", *missing]
    return Probe(True, programs.version(text), signed_in, missing, "native")


async def limits(agent: str) -> list[Window] | None:
    program = programs.find(agent)
    return await _AGENTS[agent].limits(program) if program else None
