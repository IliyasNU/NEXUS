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

import yaml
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
    elif row["type"] == "handoff.created" and data["from_agent"] == data["to_agent"]:
        return fill(TEXTS["event"]["handoff.again"], data)
    return fill(TEXTS["event"].get(row["type"], row["type"]), data)


def issue(where: str, code: str, text: str, values: dict[str, Any]) -> str:
    """What pydantic does not like. `text` is its own English wording."""
    values = {name: str(value).replace("' or '", "' или '") for name, value in values.items()}
    return f"{place(where)}: {fill(TEXTS['plan_issue'].get(code, text), values)}"


def place(where: str) -> str:
    """Where a value is, in words: "tasks.0.key" is the key of the first task."""
    words: list[str] = []
    for part in where.removeprefix("body.").split(".") if where else ["plan"]:
        if part.isdigit() and words:
            words[-1] = f"{label('one', words[-1])} {int(part) + 1}"
        else:
            words.append(part)
    return ", ".join(label("field", word) for word in words)


def usage(text: str) -> str:
    """What the command line does not understand. The parser says it in English."""
    for pattern, russian in _patterns("usage"):
        if match := pattern.fullmatch(text):
            values = {
                k: usage(v) if k == "why" else " ".join(v.split()) if k == "choices" else v
                for k, v in match.groupdict().items()
            }
            return fill(russian, values)
    return text


def error(problem: NexusError) -> str:
    values = {k: _reason(v) if isinstance(v, Exception) else v for k, v in problem.values.items()}
    if isinstance(problem, InvalidPlan):
        values["issues"] = "\n".join(issue(**i) for i in problem.issues)
    if "why" in values:
        values["why"] = detail(values["why"])
    known = TEXTS["error"].get(problem.template)
    return fill(known, values) if known else str(problem)


@functools.cache
def _patterns(*sections: str) -> list[tuple[re.Pattern[str], str]]:
    """English texts as patterns, and their translations."""
    return [
        (re.compile(re.sub(r"\\\{(\w+)\\\}", r"(?P<\1>.+)", re.escape(english)), re.DOTALL), russian)
        for section in sections
        for english, russian in TEXTS[section].items()
    ]


def detail(text: str) -> str:
    """The wording for such a text, or the text itself: what programs print stays as it is."""
    if text in TEXTS["stop_intent"]:  # older versions kept these codes, and the outcome says the same in words
        return ""
    for pattern, russian in _patterns("detail", "error"):  # what is kept with a run or an agent
        if match := pattern.fullmatch(text):
            return fill(russian, match.groupdict())
    return text


def _reason(problem: Exception) -> str:
    """Why something could not be read. The file is named by whoever tells it."""
    if isinstance(problem, yaml.MarkedYAMLError) and problem.problem_mark:
        known = (text for said, text in TEXTS["yaml"].items() if said in str(problem.problem))
        mark = problem.problem_mark
        return f"строка {mark.line + 1}, позиция {mark.column + 1}: {next(known, 'неверная запись')}"
    if isinstance(problem, OSError):
        return system_error(OSError(problem.errno, problem.strerror))
    return system_error(problem) if isinstance(problem, UnicodeError) else str(problem)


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
