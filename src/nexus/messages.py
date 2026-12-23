"""Texts for people. Code, logs and documentation are English, the interface is Russian.

The words for states, events, reasons and errors are in `messages.ru.json`. The dashboard imports the
same file, so a thing is called the same everywhere. A template inserts values with `{name}`, translates
them with `{name:section}`, and drops a part in square brackets if a value in it is missing.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from .plan import InvalidPlan
from .util import NexusError, clip, parse_iso

TEXTS: dict[str, dict[str, str]] = json.loads(Path(__file__).with_suffix(".ru.json").read_text(encoding="utf-8"))
TEXTS["any_state"] = {**TEXTS["run_state"], **TEXTS["objective_state"], **TEXTS["task_state"]}


def label(section: str, code: Any) -> str:
    """The wording for a code, or the code itself if there is none."""
    if section == "time":
        return local_time(str(code))
    key = str(code).lower() if isinstance(code, bool) else str(code)
    return TEXTS[section].get(key, key)


def fill(template: str, values: dict[str, Any]) -> str:
    def value(match: re.Match[str]) -> str:
        name, section = match.groups()
        found = values.get(name)
        return "" if found is None else label(section, found) if section else str(found)

    def optional(match: re.Match[str]) -> str:
        names = re.findall(r"\{(\w+)", match.group(1))
        return match.group(1) if all(values.get(n) not in (None, "") for n in names) else ""

    return re.sub(r"\{(\w+)(?::(\w+))?\}", value, re.sub(r"\[([^\[\]]*)\]", optional, template))


def note(data: dict[str, Any] | None) -> str:
    """Why a task waits or is blocked."""
    return fill(TEXTS["reason"].get(data["code"], data["code"]), data) if data else ""


def event(row: dict[str, Any]) -> str:
    data = dict(row["data"])
    if "error" in data:
        data["error"] = clip(str(data["error"]).split("\n")[0], 200)
    if row["type"] in ("task.waiting", "objective.waiting"):
        data["why"] = note(data)
    elif row["type"] == "task.state":
        data["why"] = note(data.get("note"))
    elif row["type"] == "verification.finished":
        data["verdict"] = label("verified", data["passed"])
    elif row["type"] == "integration.conflict":
        data["names"] = ", ".join(data["files"][:5])
    return fill(TEXTS["event"].get(row["type"], row["type"]), data)


def error(problem: NexusError) -> str:
    values = dict(problem.values)
    if isinstance(problem, InvalidPlan):
        values["issues"] = "\n".join(
            f"{i['where'] or 'план'}: {fill(TEXTS['plan_issue'].get(i['code'], i['text']), i['values'])}"
            for i in problem.issues
        )
    known = TEXTS["error"].get(problem.template)
    return fill(known, values) if known else str(problem)


def local_time(value: str) -> str:
    moment = parse_iso(value).astimezone()
    return moment.strftime("%H:%M" if moment.date() == datetime.now().astimezone().date() else "%d.%m %H:%M")
