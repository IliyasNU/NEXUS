"""The report is all a user has to decide about work that got stuck. So it holds everything that is known."""

from __future__ import annotations

import pytest

from lab import Lab
from nexus import db, report


@pytest.fixture
def lab(tmp_path, database_url):
    return Lab(tmp_path / "home", database_url, max_failures=2)


def test_report_of_work_that_got_stuck(lab, user_repo, monkeypatch):
    lab.agent("solo", recipe="files", files={"count": {"out.txt": "2\n"}})
    command = "cat out.txt | grep -qx 3 || { echo 'expected 3 | got' $(cat out.txt); exit 1; }"
    tasks = [
        {"key": "count", "title": "Count", "description": "Write the number | of lines.", "paths": ["out.txt"],
         "criteria": [{"id": "three", "text": "a | b", "check": "three"}], "checks": [{"id": "three", "run": command}]},
        {"key": "later", "title": "Later", "description": "Build on it.", "depends_on": ["count"]},
    ]  # fmt: skip
    spec = {"title": "Lines", "checks": [{"id": "all", "run": "true"}], "tasks": tasks}
    objective = lab.nexus.create_objective(lab.nexus.add_project(user_repo)["id"], spec)
    lab.nexus.remember(objective["project_id"], "note", "Seen")
    lab.run_until(lambda: lab.approval("blocked"))
    with lab.store.read() as tx:
        text = report.objective_report(tx, objective["id"])
        monkeypatch.setattr(report, "EVENTS", 5)
        short = report.objective_report(tx, objective["id"])

    plan = text.split("## План")[1].split("## Критерии")[0]
    assert "### count: Count" in plan and "Write the number | of lines." in plan and f"\n{command}\n" in plan
    assert "- Файлы: `out.txt`" in plan and "- После задач: count" in plan and "Итоговая проверка всей цели" in plan
    assert "| a \\| b |" in text  # a pipe would otherwise start a new column
    failing = text.split("## Что не проходит")[1]
    assert "Проверка `three` (count):" in failing and "expected 3 | got 2" in failing
    assert "solo (count), завершено:" in text.split("## Последняя попытка в остановленных задачах")[1]

    events = lab.rows(db.events, db.events.c.objective_id == objective["id"])
    assert f"более ранних: {len(events) - 5}." in short and "более ранних" not in text
    assert short.rstrip().endswith("Нужно ваше решение: Нужна помощь")  # the newest are kept
