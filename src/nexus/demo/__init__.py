"""The reference scenario: a small project that one agent starts and another finishes."""

from __future__ import annotations

from pathlib import Path

from ..plan import ObjectiveSpec, load_file

PLAN = Path(__file__).parent / "todo.yaml"


def objective() -> ObjectiveSpec:
    return load_file(PLAN)
