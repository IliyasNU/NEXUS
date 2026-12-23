"""The complete history of an objective as a Markdown document in the language of the interface."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from . import queries
from .db import Tx
from .messages import label, local_time
from .util import parse_iso


def objective_report(tx: Tx, objective_id: str) -> str:
    data = queries.objective(tx, objective_id)
    tasks = {t["id"]: queries.task(tx, t["id"]) for t in data["tasks"]}
    keys = {t["id"]: t["key"] for t in data["tasks"]}
    out = [f"# {data['title']}", "", data["description"], ""]
    out += [f"- Проект: {data['project_name']}", f"- Состояние: {label('objective_state', data['state'])}"]
    out += [f"- Самостоятельность: {label('autonomy', data['autonomy'])}"]
    if data["published_branch"]:
        out.append(f"- Ветка с результатом: `{data['published_branch']}`")
    out += ["", "## Критерии", ""]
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
        out += [f"- {label('memory_kind', m['kind'])}, {m['author']}: {m['text']}" for m in reversed(memory)] + [""]
    out += ["## Хронология", ""]
    events = queries.events(tx, after=0, limit=1000, objective_id=objective_id)
    out += [f"- {local_time(e['ts'])} {e['task_key'] or ''} {e['text']}".replace("  ", " ") for e in events]
    return "\n".join(out) + "\n"


def table(head: tuple[str, ...], rows: Iterable[tuple[Any, ...]]) -> list[str]:
    lines = [f"| {' | '.join(str(c).replace('|', '/').replace(chr(10), ' ') for c in row)} |" for row in rows]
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
