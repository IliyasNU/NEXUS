"""What really happened in a turn, told from the journal (Р6), and the card for the next agent (А4, А5).

Everything here is ordinary code over the journal. No model is asked, so it works just as well after the agent was killed.
"""

from __future__ import annotations

import json
import math
from typing import Any

from .rules import is_check
from .store import Row, Tx
from .types import AGENTS

CARD_LIMIT = 8_000
"""Tokens (А5)."""
GONE_WITH_IT = [
    "Переписка целиком и мысли прежнего агента",
    "Содержимое файлов, которые он читал",
    "Программы, которые он запустил",
]
SAID = 1_500


def commands(tx: Tx, chat_id: str, turn_id: str | None = None) -> list[Row]:
    """Commands that have ended, in order: `{seq, command, shell, ok, exit_code, output}`."""
    only, values = ("AND turn_id = ?", [turn_id]) if turn_id else ("", [])
    rows = tx.all(
        f"SELECT seq, type, data FROM events WHERE chat_id = ? {only} AND type IN ('tool.started', 'tool.finished') ORDER BY seq",
        chat_id, *values,
    )  # fmt: skip
    begun: dict[str, Row] = {}
    found = []
    for row in rows:
        data = json.loads(row["data"])
        if row["type"] == "tool.started":
            begun[data.get("tool_id")] = data
        elif (start := begun.pop(data.get("tool_id"), None)) and start.get("command"):
            found.append({"seq": row["seq"], "command": start["command"], "shell": start.get("shell"), "ok": bool(data.get("ok")),
                          "exit_code": data.get("exit_code"), "output": data.get("output") or ""})  # fmt: skip
    return found


def proof(tx: Tx, chat_id: str, turn_id: str, files: list[str]) -> Row:
    """`checks` and `unverified` of `turn.finished`. «Готово» never stands alone."""
    checks: dict[str, Row] = {}
    for run in commands(tx, chat_id, turn_id):
        if run["exit_code"] is not None and is_check(run["command"], run["shell"] != "powershell"):
            checks.pop(run["command"], None)
            checks[run["command"]] = run
    changed = tx.all(
        "SELECT seq, data ->> 'path' AS path FROM events WHERE chat_id = ? AND turn_id = ? AND type = 'file.changed'",
        chat_id,
        turn_id,
    )
    unverified = []
    if files and not checks:
        unverified.append("Файлы изменены, но ни одна проверка не запускалась")
    elif checks:
        last = max(run["seq"] for run in checks.values())
        if later := sorted({row["path"] for row in changed if row["seq"] > last}):
            unverified.append(f"После последней проверки менялись: {', '.join(later[:10])}")
    unverified += [f"Не прошло: {run['command'][:200]}" for run in checks.values() if run["exit_code"] != 0]
    return {
        "checks": [{"command": run["command"], "exit_code": run["exit_code"]} for run in checks.values()],
        "unverified": unverified,
    }


def tokens(text: str) -> int:
    """More than it will be: three bytes for a token is too few for both English and Russian."""
    return math.ceil(len(text.encode()) / 3)


def card(tx: Tx, chat_id: str) -> Row:
    events = [
        {**row, "data": json.loads(row["data"])}
        for row in tx.all(
            "SELECT seq, turn_id, type, data FROM events WHERE chat_id = ? AND type IN ('message.added', 'message.state', "
            "'plan.updated', 'turn.finished', 'text.done', 'agent.switched', 'permission.asked', 'permission.answered', 'undo.done') "
            "ORDER BY seq", chat_id,
        )
    ]  # fmt: skip
    said: dict[str, str] = {}
    plan: list[Row] = []
    files: dict[str, None] = {}
    notes: dict[str, str] = {}
    failed: list[str] = []
    asked: dict[str, str] = {}
    goal = ""
    for event in events:
        data = event["data"]
        match event["type"]:
            case "message.added":
                said[data["message_id"]] = data["text"]
            case "message.state" if data["state"] in ("failed", "removed"):
                said.pop(data["message_id"], None)
            case "plan.updated":
                plan = data.get("items") or []
            case "text.done":
                notes[event["turn_id"] or ""] = data["text"]
            case "turn.finished":
                files |= dict.fromkeys(data.get("files") or [])
                if data["outcome"] == "failed" and data.get("summary"):
                    failed.append(f"Работа прервалась: {data['summary'][:300]}")
            case "undo.done":
                for path in data.get("files") or []:
                    files.pop(path, None)
                failed.append("Пользователь отменил изменения одного из ходов")
            case "agent.switched":
                goal = (data.get("card") or {}).get("goal") or goal
            case "permission.asked":
                asked[data["permission_id"]] = (
                    data.get("command") or ", ".join(data.get("paths") or []) or data.get("url") or ""
                )
            case "permission.answered" if data["answer"] == "no" and data["by"] == "user":
                failed.append(f"Пользователь не разрешил: {asked.get(data['permission_id'], '')[:300]}")
    words = [text for text in said.values() if not text.startswith(GO_ON)]
    runs = commands(tx, chat_id)
    last = {run["command"]: run for run in runs}
    failed += [f"Не сработало: {run['command'][:300]}" + (f" ({_end(run['output'])})" if run["output"] else "")
               for run in last.values() if not run["ok"]]  # fmt: skip
    checks = [f"{run['command'][:300]}: код {run['exit_code']}" for run in last.values()
              if run["exit_code"] is not None and is_check(run["command"], run["shell"] != "powershell")]  # fmt: skip
    found: Row = {
        "goal": goal or (words[0][:SAID] if words else ""),
        "instructions": [text[:SAID] for text in words[0 if goal else 1 :]],
        "plan": [{"text": str(item.get("text"))[:300], "state": item.get("state")} for item in plan],
        "files": list(files),
        "checks": checks[-20:],
        "failed_attempts": list(dict.fromkeys(failed))[-20:],
        "agent_notes": [text[:SAID] for text in list(notes.values())[-4:]],
        "next_step": next((str(item.get("text")) for item in plan if item.get("state") != "done"), ""),
        "not_transferred": list(GONE_WITH_IT),
    }
    return fit(found)


def fit(found: Row) -> Row:
    """Below the limit, and what was left out is said. The newest words of the user stay longest."""
    dropped: dict[str, int] = {}

    def size() -> int:
        return tokens(text_of(found, "claude"))

    for name, least, label in (
        ("agent_notes", 1, "ранних сообщений агента"), ("failed_attempts", 5, "старых неудачных попыток"), ("checks", 5, "старых проверок"),
        ("files", 60, "изменённых файлов"), ("instructions", 3, "ранних указаний"), ("plan", 20, "пунктов плана"),
        ("agent_notes", 0, "сообщений агента"), ("files", 10, "изменённых файлов"), ("instructions", 1, "ранних указаний"),
    ):  # fmt: skip
        while size() > CARD_LIMIT - 200 and len(found.get(name) or []) > least:
            found[name] = found[name][1:]
            dropped[label] = dropped.get(label, 0) + 1
    if dropped:
        found["not_transferred"] = [
            *found["not_transferred"],
            "Не поместилось: " + ", ".join(f"{n} {what}" for what, n in dropped.items()),
        ]
    while size() > CARD_LIMIT - 50 and len(found["goal"]) > 200:
        found["goal"] = found["goal"][: len(found["goal"]) * 3 // 4]
    found["tokens"] = size()
    return found


GO_ON = "Продолжай работу"


def text_of(found: Row, before: str) -> str:
    """The card as the next agent reads it. What NEXUS knows and what an agent has claimed are told apart."""
    parts = [
        f"Ты продолжаешь работу, которую начал другой агент ({AGENTS.get(before, before)}), в этой же папке. "
        "Его переписки у тебя нет, есть только эта карточка. Файлы уже изменены: сначала посмотри, что в них сейчас.",
        f"## Цель (слова пользователя)\n{found.get('goal') or 'не записана'}",
    ]

    def section(title: str, items: list[str]) -> None:
        if items:
            parts.append(f"## {title}\n" + "\n".join(f"- {item}" for item in items))

    section("Указания пользователя, по порядку", found.get("instructions") or [])
    section("Изменённые файлы", found.get("files") or [])
    section("Последние проверки", found.get("checks") or [])
    section("Что уже не получилось", found.get("failed_attempts") or [])
    marks = {"done": "[сделано]", "active": "[в работе]", "pending": "[не начато]"}
    section(
        "План прежнего агента (не проверено)",
        [f"{marks.get(i['state'], '')} {i['text']}" for i in found.get("plan") or []],
    )
    section("Что он говорил о своей работе (не проверено)", found.get("agent_notes") or [])
    if found.get("next_step"):
        parts.append(f"## Следующий шаг\n{found['next_step']}")
    return "\n\n".join(parts)


def _end(output: str) -> str:
    lines = [line.strip() for line in output.strip().splitlines() if line.strip()]
    return lines[-1][:200] if lines else ""


def clean(given: dict[str, Any]) -> Row:
    """A card that comes back from the window, where the user may have edited it."""

    def texts(name: str) -> list[str]:
        return [str(item)[:SAID] for item in given.get(name) or [] if str(item).strip()][:200]

    plan = [
        {"text": str(i.get("text"))[:300], "state": i.get("state")}
        for i in given.get("plan") or []
        if isinstance(i, dict)
    ]
    return fit({
        "goal": str(given.get("goal") or "")[:20_000], "instructions": texts("instructions"), "plan": plan[:200],
        "files": texts("files"), "checks": texts("checks"), "failed_attempts": texts("failed_attempts"),
        "agent_notes": texts("agent_notes"), "next_step": str(given.get("next_step") or "")[:SAID],
        "not_transferred": texts("not_transferred"),
    })  # fmt: skip
