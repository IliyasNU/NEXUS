"""The programs from app/fake behind the real adapters and hosts. Needs nothing installed."""

from __future__ import annotations

import json
import sys
from pathlib import Path

FAKE = Path(__file__).resolve().parents[3] / "fake"


def scripted(root: Path, agent: str, **script) -> dict:
    file = root / f"{agent}.json"
    file.write_text(json.dumps(script), "utf-8")
    python = getattr(sys, "_base_executable", sys.executable)
    options = ["--script", str(file), "--state", str(root / f"state-{agent}")]
    return {"command": [python, str(FAKE / f"{agent}.py")], "options": options, "any_account": True}


def write(root: Path, **programs: dict) -> Path:
    file = root / "programs.json"
    file.write_text(json.dumps(programs), "utf-8")
    return file
