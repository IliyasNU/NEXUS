"""The complete history of an objective as a Markdown document in the language of the interface."""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from sqlalchemy import func, select

from . import db, queries
from .db import Row, Tx
from .messages import label, local_time
from .util import parse_iso

EVENTS = 1000


def objective_report(tx: Tx, objective_id: str) -> str:
    data = queries.objective(tx, objective_id)
    tasks = {t["id"]: queries.task(tx, t["id"]) for t in data["tasks"]}
    keys = {t["id"]: t["key"] for t in data["tasks"]}
    out = [f"# {data['title']}", "", data["description"], ""]
    out += [f"- Проект: {data['project_name']}", f"- Состояние: {label('objective_state', data['state'])}"]
    out += [f"- Самостоятельность: {label('autonomy', data['autonomy'])}"]
    if data["published_branch"]:
        out.append(f"- Ветка с результатом: `{data['published_branch']}`")
    if data["why"]:
        out.append(f"- Почему ждёт: {data['why']}")
    out += ["", "## План", ""]
    for task in data["tasks"]:
        out += plan(task, keys)
    if data["checks"]:
        out += ["### Итоговая проверка всей цели", "", *commands(data["checks"])]
    out += ["## Критерии", ""]
    out += table(
        ("Задача", "Критерий", "Состояние", "Проверка"),
        (
            (
                t["key"],
                c["text"],
                label("criterion_status", c["status"]),
                f"`{c['command']}`" if c["command"] else "ревью",
            )
            for t in data["tasks"]
            for c in t["criteria"]
        ),
    )
    out += ["", "## Запуски", ""]
    out += table(
        ("Начало", "Что", "Задача", "Кто", "Итог", "Длительность", "Начал с", "Закончил на"),
        (
            (
                local_time(r["created_at"]), label("run_kind", r["kind"]), keys.get(r["task_id"], "вся цель"),
                r["agent_id"] or "NEXUS", label("outcome", r["outcome"]) if r["outcome"] else "идёт", duration(r),
                short(r["start_commit"]), short(r["end_commit"]),
            )
            for r in data["runs"]
        ),
    )  # fmt: skip
    agents = {r["id"]: r["agent_id"] for r in data["runs"]}
    transfers = [(keys[t["id"]], h) for t in tasks.values() for h in t["handoffs"] if h["from_run_id"]]
    out += ["", "## Передачи между запусками", ""]
    out += table(
        ("Когда", "Задача", "От кого", "Кому", "Почему", "Состояние кода", "SHA-256 пакета"),
        (
            (
                local_time(h["created_at"]), key, agents[h["from_run_id"]], agents[h["to_run_id"]],
                label("outcome", h["reason"]), short(h["commit_sha"]), h["sha256"][:16],
            )
            for key, h in transfers
        ),
    )  # fmt: skip
    checks = [v for t in tasks.values() for v in t["verifications"]] + [data["final_check"]] * bool(data["final_check"])
    latest = [(keys[t["id"]], v) for t in tasks.values() for v in t["verifications"][-1:]]
    latest += [("вся цель", data["final_check"])] * bool(data["final_check"])
    failing = [(where, r) for where, v in latest for r in v["results"] if not r["passed"]]
    if failing:
        out += ["", "## Что не проходит", ""]
        for where, r in failing:
            out += [f"Проверка `{r['id']}` ({where}):", "", fenced(f"$ {r['run']}\n{r['output']}"), ""]
    blocked = [(t, [r for r in t["runs"] if r["kind"] == "work"]) for t in tasks.values() if t["state"] == "blocked"]
    if last := [(t, r) for t, work in blocked for r in work[-1:] if r["error"] or r["summary"]]:
        out += ["", "## Последняя попытка в остановленных задачах", ""]
        for t, r in last:
            text = "\n\n".join(filter(None, (r["error"], r["summary"])))
            out += [f"{r['agent_id']} ({t['key']}), {label('outcome', r['outcome'])}:", "", fenced(text), ""]
    out += ["", "## Независимые проверки", ""]
    out += table(
        ("Когда", "Что проверялось", "Код", "Итог", "Подробно"),
        (
            (
                local_time(v["created_at"]), label("purpose", v["purpose"]), short(v["commit_sha"]),
                label("verified", v["passed"]),
                ", ".join(f"{'✓' if r['passed'] else '✗'} {r['id']}" for r in v["results"]),
            )
            for v in checks
        ),
    )  # fmt: skip
    reviews = [(keys[t["id"]], r) for t in tasks.values() for r in t["reviews"]]
    if reviews:
        out += ["", "## Ревью", ""]
        out += table(
            ("Когда", "Задача", "Рецензент", "Кто это", "Вердикт", "Вывод"),
            (
                (
                    local_time(r["created_at"]), key, r["reviewer"], label("independence", r["independence"]),
                    label("verdict", r["verdict"]), r["summary"],
                )
                for key, r in reviews
            ),
        )  # fmt: skip
    out += ["", "## Расход ресурсов", ""]
    out += table(
        ("Агент", "Запусков", "Входные токены", "Из кэша", "Выходные токены", "Оценка стоимости"),
        (
            (
                u["agent_id"], u["runs"],
                *(u[k] if u["runs"] > u["unreported"] else "нет данных"
                  for k in ("input_tokens", "cached_tokens", "output_tokens")),
                f"${u['cost_usd']:.4f}" if u["cost_usd"] is not None else "нет данных",
            )
            for u in data["usage"]
        ),
    )  # fmt: skip
    out += ["", "Токены и стоимость сообщают сами программы агентов. По подписке эта сумма не списывается.", ""]
    memory = [m for m in queries.project_memory(tx, data["project_id"]) if m["objective_id"] == objective_id]
    if memory:
        out += ["## Решения и риски, записанные по ходу работы", ""]
        out += [
            f"- {label('memory_kind', m['kind'])}, {'вы' if m['author'] == 'human' else m['author']}: {m['text']}"
            for m in reversed(memory)
        ] + [""]
    out += ["## Хронология", ""]
    events = queries.events(tx, limit=EVENTS, objective_id=objective_id)[::-1]
    everything = select(func.count()).select_from(db.events).where(db.events.c.objective_id == objective_id)
    if earlier := (tx.scalar(everything) or 0) - len(events):
        out += [f"Показаны последние события, более ранних: {earlier}.", ""]
    out += [f"- {local_time(e['ts'])} {e['task_key'] or ''} {e['text']}".replace("  ", " ") for e in events]
    return "\n".join(out) + "\n"


def plan(task: Row, keys: dict[str, str]) -> list[str]:
    """What has to be done, as the user or an agent has written it."""
    out = [f"### {task['key']}: {task['title']}", ""]
    if task["description"]:
        out += [task["description"], ""]
    out.append(f"- Состояние: {label('task_state', task['state'])}" + (f": {task['why']}" if task["why"] else ""))
    if task["depends_on"]:
        out.append(f"- После задач: {', '.join(keys[i] for i in task['depends_on'])}")
    if task["paths"]:
        out.append(f"- Файлы: {', '.join(f'`{p}`' for p in task['paths'])}")
    if task["pinned_agent"]:
        out.append(f"- Исполнитель: {task['pinned_agent']}")
    if task["review"]:
        out.append("- Результат посмотрит агент, который его не писал")
    return [*out, "", *commands(task["checks"])]


def commands(checks: list[dict[str, Any]]) -> list[str]:
    return [line for c in checks for line in (f"Проверка `{c['id']}`:", "", fenced(c["run"]), "")]


def fenced(text: str) -> str:
    ticks = "`" * (max((len(m) for m in re.findall(r"`{3,}", text)), default=2) + 1)
    return f"{ticks}text\n{text.rstrip()}\n{ticks}"


def table(head: tuple[str, ...], rows: Iterable[tuple[Any, ...]]) -> list[str]:
    lines = [f"| {' | '.join(' '.join(str(c).split()).replace('|', chr(92) + '|') for c in row)} |" for row in rows]
    if not lines:
        return ["Нет."]
    return [f"| {' | '.join(head)} |", "|" + "---|" * len(head), *lines]


def short(commit: str | None) -> str:
    return commit[:10] if commit else "—"


def duration(run: dict[str, Any]) -> str:
    if not run["started_at"] or not run["finished_at"]:
        return "—"
    seconds = (parse_iso(run["finished_at"]) - parse_iso(run["started_at"])).total_seconds()
    return f"{seconds:.1f} с" if seconds < 90 else f"{seconds / 60:.0f} мин"
