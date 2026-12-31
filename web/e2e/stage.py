"""A NEXUS with simulated agents in many different states, for the dashboard tests and for looking at the pages.

uv run python web/e2e/stage.py DIRECTORY PORT
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

sys.path.insert(0, str(Path(__file__).parents[2] / "tests"))

from lab import Lab
from nexus import chats, db
from nexus.daemon import serve
from nexus.demo import scenario
from nexus.util import in_seconds, now

TODO = Path(scenario.__file__).with_name("todo.yaml")
GIT = ["git", "-c", "user.name=Dana", "-c", "user.email=dana@example.com"]


def repository(path: Path, files: dict[str, str]) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=path, check=True)
    for name, text in files.items():
        (path / name).write_text(text)
    subprocess.run(["git", "add", "-A"], cwd=path, check=True)
    subprocess.run([*GIT, "commit", "-qm", "start"], cwd=path, check=True)
    return path


def task(key: str, title: str, *depends_on: str, **more: Any) -> dict[str, Any]:
    checks = [{"id": "module", "run": f"test -s {key}.py"}, {"id": "syntax", "run": f"python3 -m py_compile {key}.py"}]
    criteria = [
        {"id": "module", "text": f"Есть модуль {key}.py", "check": "module"},
        {"id": "syntax", "text": "Код без синтаксических ошибок", "check": "syntax"},
    ]
    return {
        "key": key, "title": title, "depends_on": list(depends_on), "checks": checks, "criteria": criteria,
        "description": f"Напишите модуль `{key}.py`. Внешние библиотеки не нужны.", **more,
    }  # fmt: skip


SHOP = [
    task("schema", "Описать схему данных каталога", agent="gamma"),
    task("catalog", "Список товаров с фильтрами", "schema", agent="gamma"),
    task("search", "Поиск по названию и артикулу", "schema", agent="gamma"),
    task("cart", "Корзина и пересчёт суммы", "catalog", agent="delta"),
    task("export", "Выгрузка каталога в CSV", "catalog", agent="dots"),
    task("report", "Отчёт о продажах за месяц", "cart", "export", "search", agent="gamma"),
]
PLAN = {
    "tasks": [
        task("limits", "Ограничить число запросов с одного адреса"),
        task("errors", "Понятные ответы при превышении", "limits", review=True),
    ]
}

ANSWER = """Цены хранит `schema.py`, в **копейках**, целым числом.

1. Каталог читает их как есть.
2. Корзина складывает:
   - без скидок
   - со скидкой

| Модуль | Что делает |
|---|---|
| `catalog.py` | список |
| `cart.py` | сумма |

```python
def total(prices):
    return sum(prices)
```

Подробнее: [документация](https://example.com/prices), а <b>это</b> просто текст."""
HELP = {"title": "Страница помощи", "description": "Коротко о командах.", "tasks": [task("help", "Модуль справки")]}
OFFER = f"""Добавим страницу помощи одним файлом.

{chats.MARK}
{json.dumps(HELP)}
```"""


def main(root: Path, port: int) -> None:
    lab = Lab(root / "home", f"sqlite:///{root / 'stage.db'}")
    nexus = lab.nexus
    modules = {t["key"]: {f"{t['key']}.py": f'"""{t["title"]}."""\n\nREADY = True\n'} for t in SHOP + PLAN["tasks"]}
    todo_agents = {"capabilities": ["work"], "delay": 0.1}
    lab.agent("alpha", stop={"after": 2, "how": "quota"}, resets_in=5400, priority=1, **todo_agents)
    lab.agent("beta", capabilities=["work", "python"], delay=0.1)

    todo = nexus.add_project(repository(root / "todo-app", {"README.md": "# Список дел\n"}))
    plan = yaml.safe_load(TODO.read_text())
    folder = TODO.parent / plan.pop("protected_dir")
    plan["protected_files"] = {f"acceptance/{f.name}": f.read_text() for f in folder.glob("*.py")}
    first = nexus.create_objective(todo["id"], {**plan, "title": "Список дел в терминале"})
    lab.until_objective(first["id"], "acceptance", timeout=60)

    broken = {**modules, "search": {"search.py": "def find(:\n"}}
    work = {"recipe": "files", "capabilities": ["work"]}
    lab.agent("gamma", files=broken, delay=0.1, max_parallel=2, priority=5, **work)
    lab.agent("delta", files=modules, delay=600, **work)  # works for as long as anybody looks
    lab.agent("planner", capabilities=["plan", "review"], plan=PLAN)
    nexus.add_pool("chatgpt", "openai", "ChatGPT, вручную")
    nexus.add_agent("dots", "manual", "chatgpt", name="ChatGPT dots", capabilities=["work"])
    shop = nexus.add_project(repository(root / "shop-api", {"README.md": "# Магазин\n"}))
    big = nexus.create_objective(
        shop["id"],
        {"title": "Каталог товаров с поиском", "description": "Первая версия каталога для внутреннего портала.",
         "tasks": SHOP, "checks": [{"id": "all", "run": "python3 -m compileall -q ."}]},
    )  # fmt: skip
    lab.run_until(lambda: lab.task("search")["state"] == "blocked", timeout=60)
    nexus.create_objective(shop["id"], {"title": "Ограничить частоту запросов", "description": "100 в минуту."})
    lab.run_until(lambda: lab.approval("plan"), timeout=30)
    lab.run_until(lambda: any(r["state"] == "running" for r in lab.runs() if r["agent_id"] == "delta"))
    nexus.remember(shop["id"], "decision", "Цены храним в копейках, целым числом.")
    nexus.remember(shop["id"], "constraint", "Без внешних библиотек: сервис ставят на машину без интернета.")

    lab.agent("scribe", capabilities=["docs"], think=1.5, replies=[ANSWER, OFFER])
    lab.agent("tired", capabilities=["docs"], stop={"after": 0, "how": "quota"}, resets_in=5400)
    talks = chats.Chats(nexus)
    talks.start(shop["id"], "Где хранятся цены?", "scribe")
    lab.run_until(lambda: all(m["state"] == "finished" for m in lab.rows(db.chat_messages)))

    # Limits as a provider would report them. The numbers and the names are made up for this stage.
    windows = [
        {"name": "five_hour", "used": 0.62, "resets_at": in_seconds(7000)},
        {"name": "seven_day", "used": 0.93, "resets_at": in_seconds(3 * 86400)},
    ]
    with nexus.store.write() as tx:
        for pool in tx.find(db.pools, db.pools.c.billing == "none"):
            tx.update(db.pools, pool["id"], label=f"Имитация, {pool['id'].removeprefix('pool-')}")
        tx.update(db.pools, "pool-gamma", windows=windows, observed_at=now(), state="available")
    link = f"http://127.0.0.1:{port}/#token={nexus.config.token()}"
    serve(nexus, "127.0.0.1", port, lambda: print(json.dumps({"url": link, "objective": big["id"]}), flush=True))


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(), int(sys.argv[2]))
