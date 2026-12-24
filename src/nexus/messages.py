"""Texts for people. Code, logs and documentation are English, the interface is Russian.

The words for states, events, reasons and errors are in `messages.ru.json`. The dashboard imports the
same file, so a thing is called the same everywhere. A template inserts values with `{name}`, translates
them with `{name:section}`, and drops a part in square brackets if a value in it is missing.
"""

from __future__ import annotations

import errno
import functools
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy.exc import SQLAlchemyError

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
    for key in ("error", "detail"):
        if key in data:
            data[key] = clip(detail(str(data[key])).split("\n")[0], 200)
    if row["type"] in ("task.waiting", "objective.waiting"):
        data["why"] = note(data)
    elif row["type"] == "task.state":
        data["why"] = note(data.get("note"))
    elif row["type"] == "verification.finished":
        data["verdict"] = label("verified", data["passed"])
    elif row["type"] == "integration.conflict":
        data["names"] = ", ".join(data["files"][:5])
    elif row["type"] == "task.reassigned" and not data["agent_id"]:
        return TEXTS["event"]["task.released"]
    return fill(TEXTS["event"].get(row["type"], row["type"]), data)


def issue(where: str, code: str, text: str, values: dict[str, Any]) -> str:
    """What pydantic does not like. `text` is its own English wording."""
    return f"{where or 'план'}: {fill(TEXTS['plan_issue'].get(code, text), values)}"


def error(problem: NexusError) -> str:
    values = dict(problem.values)
    if isinstance(problem, InvalidPlan):
        values["issues"] = "\n".join(issue(**i) for i in problem.issues)
    if "why" in values:
        values["why"] = detail(values["why"])
    known = TEXTS["error"].get(problem.template)
    return fill(known, values) if known else str(problem)


@functools.cache
def _stored() -> list[tuple[re.Pattern[str], str]]:
    """The English texts that are kept with a run or an agent, as patterns, and their translations."""
    return [
        (re.compile(re.sub(r"\\\{(\w+)\\\}", r"(?P<\1>.+)", re.escape(english)), re.DOTALL), russian)
        for english, russian in (*TEXTS["detail"].items(), *TEXTS["error"].items())
    ]


def detail(text: str) -> str:
    """The wording for such a text, or the text itself: what programs print stays as it is."""
    for pattern, russian in _stored():
        if match := pattern.fullmatch(text):
            return fill(russian, match.groupdict())
    return text


def system_error(problem: OSError | UnicodeError | SQLAlchemyError) -> str:
    """What the operating system or the database refused, in words."""
    if isinstance(problem, OSError):
        code = errno.errorcode.get(problem.errno or 0, "")
        reason = TEXTS["errno"].get(code) or problem.strerror or str(problem)
        return f"{problem.filename}: {reason}" if problem.filename else reason
    if isinstance(problem, UnicodeError):
        return TEXTS["errno"]["not_text"]
    first = str(getattr(problem, "orig", None) or problem).strip().split("\n")[0]
    return fill(TEXTS["errno"]["database"], {"error": first})


def local_time(value: str) -> str:
    moment = parse_iso(value).astimezone()
    return moment.strftime("%H:%M" if moment.date() == datetime.now().astimezone().date() else "%d.%m %H:%M")
