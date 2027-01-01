"""The command line. Commands write to the database; a running NEXUS carries them out."""

from __future__ import annotations

import contextlib
import itertools
import json
import logging
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterable
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table
from sqlalchemy.exc import SQLAlchemyError

from . import __version__, background, config, db, isolation, messages, queries, report
from .agents.registry import adapter_for
from .db import Row, Tx
from .engine.engine import daemon_running
from .engine.states import OBJECTIVE_FINAL, TASK_FINAL
from .git import linux_path
from .messages import label
from .plan import load_file, validate
from .service import HUMAN, SUBSCRIPTIONS, Nexus, present
from .util import NexusError, NotFound, size_of


class Commands(typer.core.TyperGroup):
    """Shows refusals and ordinary mistakes, such as a missing file, as one line instead of a traceback."""

    def main(self, *args: Any, **kwargs: Any) -> Any:
        try:
            code = super().main(*args, **{**kwargs, "standalone_mode": False})
        except typer.TyperException as error:
            if text := messages.usage(error.format_message()):  # there is none if the help was shown instead
                errors.print(f"[red]Ошибка:[/red] {escape(text)}", soft_wrap=True)
            if text and (context := getattr(error, "ctx", None)):
                errors.print(f"[dim]Справка: {context.command_path} --help[/dim]")
            sys.exit(2)
        except (typer.Abort, KeyboardInterrupt):  # Ctrl+C
            sys.exit(130)
        sys.exit(code if isinstance(code, int) else 0)

    def invoke(self, ctx: Any) -> Any:
        try:
            return super().invoke(ctx)
        except BrokenPipeError:  # `nexus report … | head`, which is no mistake
            raise
        except NexusError as error:
            text = messages.error(error)
        except (OSError, UnicodeError, SQLAlchemyError) as error:
            text = messages.system_error(error)
        errors.print(f"[red]Ошибка:[/red] {escape(text)}", soft_wrap=True)
        raise typer.Exit(1)


class Switch(StrEnum):
    on = "on"
    off = "off"


def group(text: str) -> typer.Typer:
    return typer.Typer(help=text, no_args_is_help=True)


console, errors = Console(), Console(stderr=True)
RUN, WORK, DECIDE, CONTROL, SETUP = "Запуск", "Цели и результаты", "Решения", "Управление", "Настройка"
app = typer.Typer(
    help="NEXUS передаёт работу между независимыми ИИ-агентами так, чтобы ничего не терялось.",
    no_args_is_help=True, cls=Commands, pretty_exceptions_enable=False, add_completion=False,
)  # fmt: skip
projects = group("Проекты: репозитории, с которыми работает NEXUS.")
agents = group("Агенты: программы, которым NEXUS поручает работу.")
pools = group("Ресурсы: лимиты подписок и разрешённые траты.")
memory = group("Память проекта: решения и ограничения, которые видят все агенты.")
manual = group("Ручная передача: ChatGPT dots, Claude Duet или человек.")
for name, sub in (("project", projects), ("agent", agents), ("pool", pools), ("memory", memory), ("manual", manual)):
    app.add_typer(sub, name=name, rich_help_panel=SETUP)

Id = Annotated[str, typer.Argument(metavar="ID", help="Номер или его начало, например obj_1a2b")]
Comment = Annotated[str, typer.Option("--message", "-m", help="Комментарий")]
Yes = Annotated[bool, typer.Option("--yes", "-y", help="Не спрашивать")]


def nexus() -> Nexus:
    return Nexus(config.load())


def remind_daemon(app_: Nexus, text: str = "работа начнётся после `nexus start`.") -> None:
    """Commands only write down what the user wants. A running NEXUS carries it out."""
    if not daemon_running(app_.config.home):
        console.print(f"[yellow]NEXUS не запущен: {text}[/yellow]", soft_wrap=True)


def remind_uncommitted(app_: Nexus, project_id: str) -> None:
    if count := app_.uncommitted(project_id):
        text = f"Незакоммиченных изменений: {count}. Агенты их не увидят: они начинают с последнего коммита."
        console.print(f"[yellow]{text}[/yellow]", soft_wrap=True)


LATER = "он выполнит это после `nexus start`. До тех пор работающие агенты продолжают."


KINDS = {"obj": db.objectives, "tsk": db.tasks, "run": db.runs, "apr": db.approvals, "hnd": db.handoffs,
         "prj": db.projects, "mem": db.memory, "chk": db.checkpoints}  # fmt: skip


CHANGED = {"obj": "objective", "tsk": "task", "run": "run", "chk": "checkpoint"}


def resolve(tx: Tx, given: str) -> tuple[str, Row]:
    """Find an object by its id or the beginning of it."""
    kind = given.partition("_")[0]
    table = KINDS.get(kind)
    if table is None:
        raise NotFound("There is no {what} with id {id}", what="objective", id=given)
    found = tx.find(table, table.c.id.startswith(given, autoescape=True), limit=2)
    if len(found) != 1:
        raise NotFound("{id} does not name exactly one object", id=given)
    return kind, found[0]


def project_by_name(tx: Tx, given: str) -> Row:
    p = db.projects.c
    try:
        path = str(linux_path(given).expanduser().resolve())
    except (OSError, RuntimeError):
        path = ""
    match = (p.id == given) | (p.name == given)
    if path:
        match = match | (p.repo_path == path)
    found = tx.find(db.projects, match)
    if not found:
        raise NotFound("There is no {what} with id {id}", what="project", id=given)
    return found[0]


def show(title: str, columns: Iterable[str], rows: Iterable[Iterable[Any]]) -> None:
    table = Table(title=title, title_justify="left", header_style="bold")
    for column in columns:
        table.add_column(column)
    for row in rows:
        table.add_row(*(escape("" if cell is None else str(cell)) for cell in row))
    console.print(table if table.row_count else f"[bold]{title}[/bold]: пока пусто")


# -- running -----------------------------------------------------------------------------------------


@app.command(rich_help_panel=RUN)
def serve(
    port: Annotated[int | None, typer.Option(help="Порт")] = None,
    host: Annotated[
        str | None, typer.Option(help="Адрес. Менять не нужно, пока вы работаете на этом компьютере")
    ] = None,
    open_browser: Annotated[bool, typer.Option("--open", help="Открыть интерфейс в браузере")] = False,
    quiet: Annotated[bool, typer.Option("--quiet", hidden=True)] = False,
) -> None:
    """Запустить NEXUS в этом терминале. Обычно удобнее `nexus start`: он работает в фоне."""
    from . import daemon

    found = Nexus(config.load(host=host, port=port))
    log_to(background.log_file(found.config))
    link = login_url(found)

    def ready() -> None:
        if quiet:  # a log is no place for the key
            return
        console.print(f"NEXUS {__version__}. Интерфейс: [link={link}]{link}[/link]", soft_wrap=True)
        console.print(
            "[dim]Ссылка содержит ключ доступа, не пересылайте её. Остановить: Ctrl+C. Агенты продолжат работу.[/dim]"
        )
        if not daemon.dashboard():
            console.print(
                "[yellow]Интерфейс не собран: запустите scripts/setup.sh. Команды работают и без него.[/yellow]"
            )
        if open_browser:
            background.open_page(link)

    daemon.serve(found, found.config.host, found.config.port, ready)


def log_to(file: Path | None = None) -> None:
    """Warnings go to the terminal, and to a file as well. In the background the output is that file already."""
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if file and sys.stderr.isatty():
        handlers.append(logging.FileHandler(file, encoding="utf-8"))
    form = "%(asctime)s %(name)s %(levelname)s %(message)s"
    logging.basicConfig(level=logging.WARNING, format=form, handlers=handlers)


@app.command(rich_help_panel=RUN)
def start() -> None:
    """Запустить NEXUS в фоне. Терминал после этого можно закрыть."""
    found = nexus()
    launch(found)
    console.print(f"Интерфейс: {login_url(found)}", soft_wrap=True)


def launch(found: Nexus) -> None:
    if daemon_running(found.config.home):
        console.print("NEXUS уже работает.")
    elif background.start(found.config):
        home = os.environ.get("NEXUS_HOME")  # without it, the next command would mean another NEXUS
        stop_it = f"NEXUS_HOME={shlex.quote(home)} nexus stop" if home else "nexus stop"
        console.print(f"NEXUS работает в фоне. Остановить: {escape(stop_it)}", soft_wrap=True)
    else:
        console.print(
            "[yellow]NEXUS работает, но только пока открыто хотя бы одно окно Ubuntu: потом Windows остановит WSL "
            "вместе с ним и с агентами. Сделанное при этом сохранится.[/yellow]"
        )


@app.command(rich_help_panel=RUN)
def stop() -> None:
    """Остановить NEXUS. Работающие агенты закончат сами, следующий запуск их подхватит."""
    found = nexus()
    if not background.stop(found.config):
        console.print("NEXUS не запущен.")
        return
    console.print("NEXUS остановлен.")
    with found.store.read() as tx:
        busy = [r["agent_id"] for r in queries.active_runs(tx) if r["agent_id"] and r["executor"] == "supervised"]
    if busy:
        console.print(f"Ещё работают агенты: {', '.join(busy)}. NEXUS подхватит их после `nexus start`.")


@app.command(rich_help_panel=RUN)
def restart() -> None:
    """Перезапустить NEXUS, например после обновления. Агентов это не прерывает."""
    found = nexus()
    background.stop(found.config)
    launch(found)


@app.command(rich_help_panel=RUN)
def autostart(wanted: Annotated[Switch, typer.Argument(metavar="on|off")]) -> None:
    """Запускать NEXUS при входе в систему: `on` включает, `off` выключает."""
    background.autostart(nexus().config, wanted is Switch.on)
    console.print("NEXUS будет запускаться сам." if wanted is Switch.on else "NEXUS больше не запускается сам.")
    if wanted is Switch.on and background.on_wsl():
        console.print(
            "После входа в Windows на панели задач будет свёрнутое окно. Не закрывайте его: в нём работает NEXUS."
        )


@app.command(name="open", rich_help_panel=RUN)
def open_() -> None:
    """Открыть интерфейс в браузере. Если NEXUS не запущен, сначала запустить его."""
    found = nexus()
    if not daemon_running(found.config.home):
        launch(found)
    console.print(f"Интерфейс: {login_url(found)}", soft_wrap=True)
    background.open_page(login_url(found))


def login_url(found: Nexus) -> str:
    host = found.config.host if found.config.host not in ("127.0.0.1", "0.0.0.0", "::") else "localhost"
    return f"http://{host}:{found.config.port}/#token={found.config.token()}"  # the part after # is never sent


@app.command(rich_help_panel=RUN)
def link() -> None:
    """Показать ссылку для входа в интерфейс."""
    print(login_url(nexus()))


@app.command(hidden=True)
def engine() -> None:
    from . import daemon

    log_to()
    daemon.run_engine_only(nexus())


@app.command(rich_help_panel=RUN)
def demo(
    agent: Annotated[
        list[str] | None, typer.Option("--agent", help="Настоящие агенты, два: claude-code, codex, antigravity")
    ] = None,
    model: Annotated[list[str] | None, typer.Option("--model", help="Модель, например claude-code=haiku")] = None,
    directory: Annotated[Path | None, typer.Option("--dir", help="Где создать учебный проект")] = None,
    yes: Yes = False,
) -> None:
    """Показать главное: один агент начинает проект, NEXUS падает, лимит кончается, другой агент заканчивает."""
    from .demo.scenario import Scenario

    chosen = agent or []
    if chosen:
        if len(chosen) < 2:
            raise typer.BadParameter("нужны хотя бы два агента: первый начинает, второй заканчивает")
        console.print(
            f"Будут работать настоящие агенты: {', '.join(chosen)}. Это потратит часть лимита ваших подписок."
        )
        if not yes and not typer.confirm("Продолжить?"):
            raise typer.Exit()
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "nexus"
    cache.mkdir(parents=True, exist_ok=True)
    root = directory or Path(tempfile.mkdtemp(prefix=f"demo-{datetime.now():%m%d-%H%M}-", dir=cache))
    settings = {name: {"model": value} for name, _, value in (item.partition("=") for item in model or []) if value}
    ok = Scenario(console, root.resolve(), chosen, settings).run(timeout=1800 if chosen else 120)
    raise typer.Exit(0 if ok else 1)


@app.command(rich_help_panel=RUN)
def doctor(
    as_json: Annotated[bool, typer.Option("--json", help="Вывести диагностику в формате JSON")] = False,
) -> None:
    """Проверить, всё ли готово к работе на этом компьютере."""
    from . import daemon

    home = config.load()
    problems = 0
    checks: list[dict[str, Any]] = []

    def line(ok: bool | None, what: str, detail: str = "") -> None:
        nonlocal problems
        problems += ok is False
        checks.append({"name": what, "ok": ok, "detail": detail})
        if not as_json:
            mark = {True: "[green]✓[/green]", False: "[red]✗[/red]", None: "[yellow]![/yellow]"}[ok]
            console.print(f"{mark} {what}" + (f"  [dim]{escape(detail)}[/dim]" if detail else ""), soft_wrap=True)

    git: list[str] = []
    if shutil.which("git"):
        git = subprocess.run(["git", "--version"], capture_output=True, text=True, check=False).stdout.split()
    version = tuple(int(x) for x in git[2].split(".")[:2]) if len(git) > 2 else (0, 0)
    line(version >= (2, 38), "git 2.38 или новее", " ".join(git[2:3]) or "не найден")
    line(sys.version_info >= (3, 12), "Python 3.12 или новее", sys.version.split()[0])
    on_windows_disk = str(home.home).startswith("/mnt/")
    line(not on_windows_disk, "Служебный каталог на диске Linux", str(home.home))
    if on_windows_disk and not as_json:
        console.print("   Перенесите его: на дисках Windows не работают блокировки файлов. Задайте NEXUS_HOME=~/.nexus")
    free, taken = background.free_space(home) / 1e9, size_of(home.home) / 1e9
    line(free > 5 or None, "Место на диске", f"свободно {free:.0f} ГБ, NEXUS занимает {taken:.1f} ГБ")
    works, why = isolation.works()
    if home.isolation == "none":
        line(None, "Изоляция агентов выключена в настройках", "агенты могут прочитать файлы NEXUS и ключ доступа")
    elif works:
        line(True, "Изоляция агентов (bubblewrap)")
    else:
        line(False if home.isolation == "bwrap" else None, "Изоляция агентов не работает", messages.detail(why))
    diag: dict[str, Any] | None = None
    db_error = ""
    try:
        found = Nexus(home)
        with found.store.read() as tx:
            diag = queries.diagnostics(tx, home)
        line(True, "База данных", "SQLite" if found.store.sqlite else "PostgreSQL")
        if diag["db"]["integrity_ok"]:
            line(True, "Целостность базы данных", diag["db"]["integrity_detail"])
        else:
            line(False, "Целостность базы данных", diag["db"]["integrity_detail"])
        if diag["stalled_runs"]:
            ids = ", ".join(r["id"] for r in diag["stalled_runs"][:5])
            line(None, f"Зависшие запуски: {len(diag['stalled_runs'])}", ids)
        else:
            line(True, "Зависшие запуски", "нет")
        if diag["paused"]:
            line(None, "NEXUS на глобальной паузе", "nexus resume-all")
    except Exception as error:
        db_error = str(error)
        line(False, "База данных", db_error)
    if daemon_running(home.home):
        line(True, "NEXUS запущен")
    else:
        line(None, "NEXUS не запущен", "nexus start")
    if daemon.dashboard():
        line(True, "Интерфейс собран")
    else:
        line(None, "Интерфейс не собран", "scripts/setup.sh, нужен Node.js 22 или новее")
    for adapter in queries.adapters():
        state = adapter["probe"]["status"]
        # Others are supported too, but nobody misses them.
        if adapter["name"] in SUBSCRIPTIONS or (
            adapter["automated"] and adapter["name"] != "mock" and state == "ready"
        ):
            hint = {"not_installed": adapter["install_hint"], "not_signed_in": adapter["login_hint"]}.get(state, "")
            detail = " · ".join(x for x in (label("probe", state), adapter["probe"]["version"], hint) if x)
            line(True if state == "ready" else None, adapter["title"], detail)
    if home.isolation != "none" and works:
        with contextlib.suppress(Exception), Nexus(home).store.read() as tx:  # the database is reported above
            for agent in queries.agents(tx):
                if links := isolation.replaceable(adapter_for(agent["adapter"], agent["config"]).state_paths()):
                    names = ", ".join(path.name for path in links)
                    detail = f"агент мог бы подменить их для ваших сеансов: nexus agent login {agent['id']}"
                    line(None, f"Настройки {agent['name']} — ссылки: {names}", detail)
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "CODEX_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        if os.environ.get(name):
            line(None, f"Задана переменная {name}", "NEXUS не передаёт её агентам, чтобы не включилась платная оплата")
    if as_json:
        payload: dict[str, Any] = {
            **(
                diag
                or {
                    "version": __version__,
                    "running": daemon_running(home.home),
                    "paused": False,
                    "db": {
                        "backend": "sqlite" if home.db_url.startswith("sqlite") else "postgresql",
                        "schema_version": None,
                        "integrity_ok": False,
                        "integrity_detail": db_error,
                    },
                    "disk": {"free_bytes": background.free_space(home), "home_bytes": size_of(home.home)},
                    "isolation": {"mode": home.isolation, "works": works, "detail": messages.detail(why)},
                    "counts": {},
                    "stalled_runs": [],
                    "recent_errors": [],
                    "agents": [],
                    "log_tail": [],
                }
            ),
            "ok": problems == 0,
            "problems": problems,
            "checks": checks,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    raise typer.Exit(1 if problems else 0)


@app.command(rich_help_panel=RUN)
def backup(
    path: Annotated[Path, typer.Argument(metavar="PATH", help="Файл для резервной копии базы данных")],
) -> None:
    """Создать резервную копию базы данных SQLite с проверкой целостности."""
    info = nexus().backup_database(path)
    size_kb = info["size_bytes"] / 1024
    console.print(
        f"Резервная копия создана: {escape(info['path'])} ({size_kb:.1f} КБ, целостность проверена).",
        soft_wrap=True,
    )


# -- objectives --------------------------------------------------------------------------------------


@app.command(rich_help_panel=WORK)
def submit(
    project: Annotated[str, typer.Argument(metavar="PROJECT", help="Имя проекта или путь к репозиторию")],
    plan: Annotated[Path | None, typer.Argument(metavar="[PLAN.yaml]", help="Готовый план")] = None,
    title: Annotated[str | None, typer.Option("--title", "-t", help="Что нужно получить")] = None,
    text: Annotated[str | None, typer.Option("--text", help="Подробное описание")] = None,
    check: Annotated[list[str] | None, typer.Option("--check", help="Команда, которая должна пройти в конце")] = None,
    autonomy: Annotated[str | None, typer.Option(help="manual, supervised или autonomous")] = None,
) -> None:
    """Поставить цель. Без плана его составит агент. Параметры важнее того, что написано в плане."""
    found = nexus()
    with found.store.read() as tx:
        project_id = project_by_name(tx, project)["id"]
    given = {"title": title, "description": text, "autonomy": autonomy}
    spec: dict[str, Any] = load_file(plan).model_dump() if plan else {"title": "", "checks": []}
    spec.update({k: v for k, v in given.items() if v is not None})
    taken = {c["id"] for c in spec["checks"]}
    free = (name for n in itertools.count(1) if (name := f"check-{n}") not in taken)
    spec["checks"] += [{"id": next(free), "run": command} for command in check or []]
    created = found.create_objective(project_id, validate(spec))
    console.print(f"Цель [bold]{created['id']}[/bold]: {label('objective_state', created['state'])}")
    remind_uncommitted(found, project_id)
    remind_daemon(found)


@app.command(rich_help_panel=WORK)
def status(given: Annotated[str | None, typer.Argument(metavar="[ID]")] = None) -> None:
    """Что происходит сейчас. С номером цели: её задачи и запуски."""
    found = nexus()
    with found.store.read() as tx:
        if given:
            _, row = resolve(tx, given)
            show_objective(queries.objective(tx, row.get("objective_id") or row["id"]))
            return
        state = queries.overview(tx, finished=5)
    remind_daemon(found)
    show(
        "Цели", ("Номер", "Проект", "Цель", "Состояние", "Готово задач"),
        (
            (o["id"], next(p["name"] for p in state["projects"] if p["id"] == o["project_id"]), o["title"],
             objective_state(o), f"{o['tasks'].get('done', 0)} из {sum(o['tasks'].values())}")
            for o in state["objectives"]
        ),
    )  # fmt: skip
    if state["active_runs"]:
        show(
            "Сейчас работают", ("Запуск", "Кто", "Что", "Задача", "Последнее действие"),
            (
                (r["id"], r["agent_id"] or "NEXUS", label("run_kind", r["kind"]), r["task_key"],
                 (r["activity"] or {}).get("text", "").split("\n")[0][:70])
                for r in state["active_runs"]
            ),
        )  # fmt: skip
    if state["approvals"]:
        show_approvals(state["approvals"])


def objective_state(o: Row) -> str:
    if o["held"] and o["state"] not in OBJECTIVE_FINAL:
        return label("task_state", "paused")
    return label("objective_state", "waiting" if o["waits"] else o["state"]) + (f": {o['why']}" if o["why"] else "")


def show_objective(o: dict[str, Any]) -> None:
    console.print(f"[bold]{escape(o['title'])}[/bold]  {escape(objective_state(o))}")
    show(
        "Задачи", ("Номер", "Ключ", "Название", "Состояние", "Критерии", "Почему"),
        (
            (t["id"], t["key"], t["title"],
             label("task_state", "paused" if t["held"] and t["state"] not in TASK_FINAL else t["state"]),
             f"{sum(c['status'] == 'passed' for c in t['criteria'])} из {len(t['criteria'])}", messages.note(t["note"]))
            for t in o["tasks"]
        ),
    )  # fmt: skip
    show(
        "Запуски", ("Номер", "Что", "Кто", "Итог", "Длительность"),
        (
            (r["id"], label("run_kind", r["kind"]), r["agent_id"] or "NEXUS",
             label("outcome", r["outcome"]) if r["outcome"] else label("run_state", r["state"]), report.duration(r))
            for r in o["runs"]
        ),
    )  # fmt: skip


@app.command(rich_help_panel=WORK)
def events(
    follow: Annotated[bool, typer.Option("--follow", "-f", help="Показывать новые события по мере появления")] = False,
    limit: Annotated[int, typer.Option(help="Сколько последних событий показать", min=1, max=1000)] = 40,
) -> None:
    """История: что и когда произошло."""
    found = nexus()

    def out(rows: list[Row]) -> int:
        for row in rows:
            where = " ".join(x for x in (row["project_name"], row["task_key"]) if x)
            line = f"[dim]{messages.local_time(row['ts'])}[/dim] [cyan]{escape(where)}[/cyan] {escape(row['text'])}"
            console.print(line)
        return rows[-1]["id"] if rows else 0

    with found.store.read() as tx:
        cursor = out(queries.events(tx, limit=limit)[::-1])
    while follow:
        time.sleep(0.5)
        with found.store.read() as tx:
            cursor = out(queries.events(tx, after=cursor, limit=500)) or cursor


@app.command(name="report", rich_help_panel=WORK)
def report_(given: Id, output: Annotated[Path | None, typer.Option("--output", "-o", help="Файл")] = None) -> None:
    """Полная история цели в формате Markdown."""
    found = nexus()
    with found.store.read() as tx:
        _, row = resolve(tx, given)
        text = report.objective_report(tx, row.get("objective_id") or row["id"])
    if output:
        output.write_text(text, encoding="utf-8")
    else:
        print(text)


@app.command(rich_help_panel=WORK)
def diff(given: Id) -> None:
    """Что изменила цель, задача, запуск или контрольная точка."""
    found = nexus()
    with found.store.read() as tx:
        kind, row = resolve(tx, given)
        project_id, old, new = queries.change_range(tx, CHANGED.get(kind, "objective"), row["id"])
    print(found.hub(project_id).diff(old, new), end="")


@app.command(name="export", rich_help_panel=WORK)
def export_(given: Id, directory: Annotated[Path, typer.Argument(metavar="DIR", help="Новый каталог")]) -> None:
    """Сохранить файлы цели, задачи или запуска, чтобы запустить и проверить их до приёмки."""
    found = nexus()
    with found.store.read() as tx:
        kind, row = resolve(tx, given)
        project_id, _, new = queries.change_range(tx, CHANGED.get(kind, "objective"), row["id"])
    target = directory.expanduser().resolve()
    if target.exists() and not (target.is_dir() and not any(target.iterdir())):
        raise NexusError("{path} is there already. Name a new directory", path=target)
    found.hub(project_id).export(new, target)
    console.print(f"Готово: {escape(str(target))}", soft_wrap=True)


@app.command(rich_help_panel=WORK)
def brief(given: Id) -> None:
    """Что именно агент получил от NEXUS перед запуском."""
    found = nexus()
    with found.store.read() as tx:
        kind, row = resolve(tx, given)
        if kind == "run":
            row = next(iter(tx.find(db.handoffs, db.handoffs.c.to_run_id == row["id"])), {"id": given})
        print(queries.brief(tx, row["id"])["brief"])


# -- control -----------------------------------------------------------------------------------------


def show_approvals(rows: list[Row]) -> None:
    show(
        "Ждут вашего решения", ("Номер", "Что", "Проект", "Подробности"),
        ((a["id"], label("approval", a["kind"]), a["project_name"], explain_approval(a)) for a in rows),
    )  # fmt: skip


def explain_approval(a: Row) -> str:
    detail = a["detail"]
    subject = ", ".join(x for x in (a["objective_title"], a["task_key"]) if x)
    match a["kind"]:
        case "review":
            return " ".join([f"{subject}. {label('why_review', detail['why'])}", *a["judge"]])
        case "blocked":
            failing = "".join(f". Не проходит: {check['run']}" for check in a["failing"])
            return f"{subject}: {messages.note(detail)}{failing}"
        case "spend":
            return f"{detail['pool_id']}: до ${detail['usd']:.2f}"
        case "accept":
            return f"{subject}. Ветка {detail['branch']}"
    return f"{subject}, задач: {detail.get('tasks', '?')}"


@app.command(rich_help_panel=DECIDE)
def approvals() -> None:
    """Что ждёт вашего решения."""
    with nexus().store.read() as tx:
        show_approvals(queries.approvals(tx))


def decide(given: str, approve: bool, comment: str) -> None:
    found = nexus()
    with found.store.read() as tx:
        _, row = resolve(tx, given)
    found.decide(row["id"], approve, comment)
    console.print(f"{label('approval', row['kind'])}: {label('approval_state', 'approved' if approve else 'rejected')}")
    if row["kind"] == "accept" and approve:
        with found.store.read() as tx:
            repo = tx.get(db.projects, row["project_id"])["repo_path"]
        merge = shlex.join(["git", "-C", repo, "merge", row["detail"]["branch"]])
        console.print(f"В репозитории появится ветка с результатом. Влить её: {escape(merge)}", soft_wrap=True)
    if row["kind"] == "plan" and not approve:
        with found.store.read() as tx:
            state = tx.get(db.objectives, row["objective_id"])["state"]
        console.print("Агент составит другой план." if state == "planning" else "Цель отменена.")
    remind_daemon(found)


@app.command(rich_help_panel=DECIDE)
def approve(given: Id, comment: Comment = "") -> None:
    """Согласиться: план, результат задачи, приёмка, траты, повтор."""
    decide(given, True, comment)


@app.command(rich_help_panel=DECIDE)
def reject(given: Id, comment: Comment = "") -> None:
    """Отклонить. Напишите в комментарии, что исправить. План без комментария отменяется вместе с целью."""
    decide(given, False, comment)


def on_work(given: str, for_task: Callable[[Nexus, str], None], for_objective: Callable[[Nexus, str], None]) -> None:
    found = nexus()
    with found.store.read() as tx:
        kind, row = resolve(tx, given)
    if kind not in ("tsk", "obj"):
        raise NexusError("{id} is neither an objective nor a task", id=given)
    (for_task if kind == "tsk" else for_objective)(found, row["id"])
    console.print("Готово.")
    remind_daemon(found, LATER)


@app.command(rich_help_panel=CONTROL)
def pause(given: Id) -> None:
    """Поставить на паузу цель или задачу. Агент остановится, его работа сохранится."""
    on_work(given, lambda n, i: n.set_held("task", i, True), lambda n, i: n.set_held("objective", i, True))


@app.command(rich_help_panel=CONTROL)
def resume(given: Id) -> None:
    """Продолжить после паузы."""
    on_work(given, lambda n, i: n.set_held("task", i, False), lambda n, i: n.set_held("objective", i, False))


@app.command("pause-all", rich_help_panel=CONTROL)
def pause_all() -> None:
    """Поставить весь NEXUS на паузу. Новые запуски агентов не начнутся, текущие сохранят контрольную точку."""
    found = nexus()
    found.set_paused(True)
    console.print("NEXUS поставлен на паузу.")
    remind_daemon(found, LATER)


@app.command("resume-all", rich_help_panel=CONTROL)
def resume_all() -> None:
    """Снять глобальную паузу NEXUS."""
    found = nexus()
    found.set_paused(False)
    console.print("Глобальная пауза снята.")
    remind_daemon(found)


@app.command(rich_help_panel=CONTROL)
def cancel(given: Id) -> None:
    """Отменить цель или задачу вместе со всем, что от неё зависит."""
    on_work(given, lambda n, i: n.cancel_task(i), lambda n, i: n.cancel_objective(i))


@app.command(rich_help_panel=CONTROL)
def reassign(
    given: Id, agent: Annotated[str | None, typer.Argument(metavar="[AGENT]", help="Пусто: выбирает NEXUS")] = None
) -> None:
    """Передать задачу другому агенту. Работающий агент остановится, новый продолжит с его места."""
    found = nexus()
    with found.store.read() as tx:
        _, row = resolve(tx, given)
    found.reassign_task(row["id"], agent)
    console.print("Готово.")
    if agent:
        with found.store.read() as tx:
            chosen = tx.get(db.agents, agent)
            why = queries.obstacle(chosen, tx.get(db.pools, chosen["pool_id"]), found.config.quota_soft_limit)
        if why:
            console.print(f"[yellow]Но сейчас {agent}: {why}. Задача будет ждать.[/yellow]")
    remind_daemon(found, LATER)


@app.command(rich_help_panel=DECIDE)
def retry(given: Id, comment: Comment = "") -> None:
    """Вернуть в работу остановленную задачу. Комментарий прочитает агент."""
    found = nexus()
    with found.store.read() as tx:
        _, row = resolve(tx, given)
    found.retry_task(row["id"], comment)
    console.print("Готово.")
    remind_daemon(found)


@app.command(rich_help_panel=CONTROL)
def drill(given: Id) -> None:
    """Учение: оборвать работающего агента, как будто у него кончился лимит."""
    found = nexus()
    with found.store.read() as tx:
        _, row = resolve(tx, given)
    found.simulate_quota(row["id"])
    console.print("Агент остановится, его работа сохранится, продолжит следующий.")
    remind_daemon(found, LATER)


# -- projects and memory -------------------------------------------------------------------------------


@projects.command("add")
def project_add(
    path: Annotated[Path, typer.Argument(help="Путь к git-репозиторию")],
    name: Annotated[str | None, typer.Option(help="Имя проекта")] = None,
    branch: Annotated[str | None, typer.Option(help="Ветка, от которой начинать")] = None,
    setup: Annotated[
        list[str] | None, typer.Option(help="Команда, которая готовит чистую копию, например npm ci")
    ] = None,
    command: Annotated[list[str] | None, typer.Option(help="Команда, разрешённая агентам без изоляции")] = None,
    new: Annotated[bool, typer.Option("--new", help="Создать пустой репозиторий в новом каталоге")] = False,
) -> None:
    """Добавить проект. Сам репозиторий при этом не меняется."""
    found = nexus()
    row = found.add_project(path, name, branch, {"setup": setup or [], "commands": command or []}, new)
    show_project(row)
    remind_uncommitted(found, row["id"])
    if row["settings"]["setup"] and not setup:
        cmd = f"nexus project set {shlex.quote(row['name'])} --setup …"
        console.print(f"[dim]Подготовку NEXUS определил сам. Изменить: {escape(cmd)}[/dim]")


def show_project(row: Row) -> None:
    console.print(f"Проект [bold]{escape(row['name'])}[/bold], ветка {escape(row['default_branch'])}")
    for title, name in (("Подготовка", "setup"), ("Команды для агентов", "commands")):
        if row["settings"].get(name):
            console.print(f"{title}: {escape('; '.join(row['settings'][name]))}")


@projects.command("set")
def project_set(
    project: str,
    name: Annotated[str | None, typer.Option(help="Новое имя")] = None,
    path: Annotated[Path | None, typer.Option(help="Куда перенесён репозиторий")] = None,
    branch: Annotated[str | None, typer.Option(help="Ветка, от которой начинать новые цели")] = None,
    setup: Annotated[
        list[str] | None, typer.Option(help="Команда подготовки. Заменяет прежние, пустая убирает")
    ] = None,
    command: Annotated[list[str] | None, typer.Option(help="Команда, разрешённая агентам без изоляции")] = None,
) -> None:
    """Изменить настройки проекта. Без параметров показывает их."""
    found = nexus()
    with found.store.read() as tx:
        project_id = project_by_name(tx, project)["id"]
    given = {"setup": setup, "commands": command}
    settings = {name: [line for line in lines if line.strip()] for name, lines in given.items() if lines}
    show_project(found.update_project(project_id, settings, branch, name, path))


@projects.command("remove")
def project_remove(project: str, yes: Yes = False) -> None:
    """Забыть проект: его цели, историю и память. Сам репозиторий и принятые ветки остаются."""
    found = nexus()
    with found.store.read() as tx:
        row = project_by_name(tx, project)
        goals = len(tx.find(db.objectives, db.objectives.c.project_id == row["id"]))
    console.print(f"Проект [bold]{escape(row['name'])}[/bold], целей: {goals}. Их история удалится безвозвратно.")
    if yes or typer.confirm("Удалить?"):
        found.remove_project(row["id"])
        console.print(f"Удалено. Репозиторий остался на месте: {escape(row['repo_path'])}")


@projects.command("list")
def project_list() -> None:
    """Показать проекты."""
    with nexus().store.read() as tx:
        rows = tx.find(db.projects, order=db.projects.c.name)
    show("Проекты", ("Имя", "Репозиторий", "Ветка", "Номер"),
         ((p["name"], p["repo_path"], p["default_branch"], p["id"]) for p in rows))  # fmt: skip


@memory.command("list")
def memory_list(project: str) -> None:
    """Показать записи проекта."""
    with nexus().store.read() as tx:
        rows = queries.project_memory(tx, project_by_name(tx, project)["id"])
    active = [m for m in rows if m["status"] == "active"]
    names = {HUMAN: "вы"}
    cells = ((m["id"], label("memory_kind", m["kind"]), names.get(m["author"], m["author"]), m["text"]) for m in active)
    show("Память проекта", ("Номер", "Вид", "Автор", "Запись"), cells)


@memory.command("add")
def memory_add(project: str, text: str, kind: Annotated[str, typer.Option()] = "decision") -> None:
    """Записать решение или ограничение для всех агентов."""
    found = nexus()
    with found.store.read() as tx:
        project_id = project_by_name(tx, project)["id"]
    found.remember(project_id, kind, text)
    console.print("Записано.")


@memory.command("edit")
def memory_edit(given: Id, text: str) -> None:
    """Исправить запись."""
    found = nexus()
    with found.store.read() as tx:
        _, row = resolve(tx, given)
    found.edit_memory(row["id"], text=text)
    console.print("Записано.")


@memory.command("retire")
def memory_retire(given: Id) -> None:
    """Убрать запись: агенты её больше не увидят, в истории она останется."""
    found = nexus()
    with found.store.read() as tx:
        _, row = resolve(tx, given)
    found.edit_memory(row["id"], status="retired")
    console.print("Убрано.")


# -- agents and pools --------------------------------------------------------------------------------


def show_agents(rows: list[Row]) -> None:
    show(
        "Агенты", ("Имя", "Тип", "Ресурс", "Состояние", "Версия", "Подробности"),
        (
            (a["id"], a["adapter"], a["pool_id"], label("health", a["health"]) if a["enabled"] else "выключен",
             a["version"], queries.problem(a))
            for a in rows
        ),
    )  # fmt: skip


@agents.command("list")
def agent_list() -> None:
    """Показать агентов."""
    with nexus().store.read() as tx:
        show_agents(queries.agents(tx))


@agents.command("detect")
def agent_detect() -> None:
    """Найти установленные программы, в которые выполнен вход, и добавить их."""
    added = nexus().register_installed()
    show_agents(added)
    if not added:
        console.print("Новых нет. Что установлено и чего не хватает, покажет `nexus doctor`.")


@agents.command("add")
def agent_add(
    agent_id: Annotated[str, typer.Argument(metavar="ID", help="Имя, например duet")],
    adapter: Annotated[str, typer.Argument(help="claude-code, codex, antigravity, gemini-cli, manual или mcp")],
    pool: Annotated[str, typer.Argument(help="Ресурс, из которого агент расходует лимит")],
    model: Annotated[str | None, typer.Option(help="Модель")] = None,
    effort: Annotated[str | None, typer.Option(help="Глубина рассуждений, если агент её поддерживает")] = None,
    role: Annotated[list[str] | None, typer.Option(help="work, review, plan или навык. Можно несколько раз")] = None,
    priority: Annotated[int, typer.Option(help="Больше значит раньше", min=-1000, max=1000)] = 0,
    parallel: Annotated[int, typer.Option(help="Сколько задач одновременно", min=1, max=32)] = 1,
) -> None:
    """Добавить агента."""
    found = nexus()
    settings = {k: v for k, v in (("model", model), ("effort", effort)) if v}
    found.add_agent(
        agent_id, adapter, pool, capabilities=role, config=settings, priority=priority, max_parallel=parallel
    )
    show_agents([found.probe_agent(agent_id)])


@agents.command("set")
def agent_set(
    agent_id: str,
    name: Annotated[str | None, typer.Option(help="Как показывать в интерфейсе")] = None,
    model: Annotated[str | None, typer.Option(help="Модель. Пусто: решает сама программа")] = None,
    effort: Annotated[str | None, typer.Option(help="Глубина рассуждений. Пусто: решает сама программа")] = None,
    role: Annotated[list[str] | None, typer.Option(help="work, review, plan или навык. Заменяет прежние")] = None,
    priority: Annotated[int | None, typer.Option(help="Больше значит раньше", min=-1000, max=1000)] = None,
    parallel: Annotated[int | None, typer.Option(help="Сколько задач одновременно", min=1, max=32)] = None,
) -> None:
    """Изменить настройки агента. Без параметров показывает его."""
    found = nexus()
    given = {"name": name, "capabilities": role, "priority": priority, "max_parallel": parallel}
    changes: dict[str, Any] = {k: v for k, v in given.items() if v is not None}
    if model is not None or effort is not None:
        with found.store.read() as tx:
            stored = tx.get(db.agents, agent_id)["config"]
        wanted = {**stored, **{k: v for k, v in (("model", model), ("effort", effort)) if v is not None}}
        changes["config"] = {k: v for k, v in wanted.items() if v != ""}
    show_agents([found.update_agent(agent_id, **changes)])


@agents.command("login")
def agent_login(
    agent_id: str,
    shared: Annotated[bool, typer.Option("--shared", help="Вернуться к общему входу с вашими сеансами")] = False,
) -> None:
    """Отдельный вход только для NEXUS. Тогда агент не видит и не меняет ничего из ваших собственных сеансов."""
    show_agents([nexus().sign_in_agent(agent_id, own=not shared)])


@agents.command("remove")
def agent_remove(agent_id: str) -> None:
    """Убрать агента. Его работа останется в истории, закреплённые за ним задачи возьмут другие."""
    nexus().remove_agent(agent_id)
    console.print("Убран.")


@agents.command("probe")
def agent_probe(agent_id: str) -> None:
    """Проверить агента: версия, вход, остаток лимита. Лимит не тратится."""
    show_agents([nexus().probe_agent(agent_id)])


@agents.command("enable")
def agent_enable(agent_id: str) -> None:
    """Включить агента."""
    show_agents([nexus().update_agent(agent_id, enabled=True)])


@agents.command("disable")
def agent_disable(agent_id: str) -> None:
    """Выключить агента: новых задач он не получит."""
    show_agents([nexus().update_agent(agent_id, enabled=False)])


@pools.command("list")
def pool_list() -> None:
    """Показать лимиты."""
    with nexus().store.read() as tx:
        rows = [queries.pool(p) for p in queries.pools(tx)]

    def windows(pool: Row) -> str:
        return ", ".join(f"{label('window', w['name'])}: {w['used']:.0%}" for w in pool["windows"] if w["current"])

    show(
        "Ресурсы", ("Имя", "Провайдер", "Оплата", "Состояние", "Использовано", "Сброс", "Траты"),
        (
            (p["id"], p["provider"], label("billing", p["billing"]), label("pool_state", p["state"]), windows(p),
             messages.local_time(p["resets_at"]) if p["resets_at"] else "",
             f"${p['spent_usd']:.2f} из ${p['authorized_usd']:.2f}" if p["billing"] == "api" else "")
            for p in rows
        ),
    )  # fmt: skip


@pools.command("add")
def pool_add(
    pool_id: Annotated[str, typer.Argument(metavar="ID")],
    provider: Annotated[str, typer.Argument(help="anthropic, openai, google…")],
    title: Annotated[str, typer.Option(help="Как показывать в интерфейсе")] = "",
    billing: Annotated[str, typer.Option(help="subscription, api или none")] = "subscription",
) -> None:
    """Добавить ресурс: подписку или платный API."""
    nexus().add_pool(pool_id, provider, title or pool_id, billing)
    console.print("Готово.")


@pools.command("remove")
def pool_remove(pool_id: str) -> None:
    """Убрать ресурс, которым больше никто не пользуется."""
    nexus().remove_pool(pool_id)
    console.print("Убран.")


@pools.command("authorize")
def pool_authorize(
    pool_id: str, usd: Annotated[float, typer.Argument(help="Сколько всего можно потратить, $")]
) -> None:
    """Разрешить траты платному API. Без этого NEXUS денег не тратит."""
    nexus().authorize_spending(pool_id, usd)
    console.print("Готово.")


@pools.command("available")
def pool_available(pool_id: str) -> None:
    """Сообщить, что лимит снова есть."""
    found = nexus()
    found.mark_pool_available(pool_id)
    console.print("Готово.")
    remind_daemon(found)


# -- collaborators -------------------------------------------------------------------------------------


def handed_out(tx: Tx, given: str) -> Row:
    """The open run of a task that somebody works on outside of NEXUS, by its own id or that of the task."""
    kind, row = resolve(tx, given)
    r = db.runs.c
    same = r.task_id == (row["id"] if kind == "tsk" else row.get("task_id"))
    found = tx.find(db.runs, same, r.executor == "external", r.state != "finished")
    if not found:
        raise NexusError("Nobody outside of NEXUS works on this task now")
    if kind == "run" and row["id"] != found[0]["id"]:
        raise NexusError("{run} is over. The task goes on as {newer}", run=row["id"], newer=found[0]["id"])
    if found[0]["state"] == "created":
        raise NexusError("The task is still being prepared. Try again in a moment")
    return found[0]


@manual.command("export")
def manual_export(given: Id, output: Annotated[Path | None, typer.Option("--output", "-o")] = None) -> None:
    """Собрать пакет для агента, которого NEXUS не может запустить сам."""
    from . import bundle

    with nexus().store.read() as tx:
        run = handed_out(tx, given)
    target = output or Path(f"nexus-{run['id']}.zip")
    target.write_bytes(bundle.export(Path(run["workspace"])))
    console.print(f"Пакет: {escape(str(target))}. Внутри BRIEF.md с заданием и проект.")


@manual.command("submit")
def manual_submit(
    given: Id,
    summary: Annotated[str, typer.Option("--message", "-m", help="Что сделано и что осталось")],
    patch: Annotated[Path | None, typer.Option(help="git-патч")] = None,
    archive: Annotated[Path | None, typer.Option("--zip", help="Архив с изменёнными файлами")] = None,
    unfinished: Annotated[
        bool, typer.Option("--unfinished", help="Работа не закончена. Сделанное сохранится, задача останется в работе")
    ] = False,
) -> None:
    """Сдать результат. NEXUS проверит его так же, как работу любого агента."""
    found = nexus()
    with found.store.read() as tx:
        run = handed_out(tx, given)
    if patch or archive:
        text = patch.read_bytes().decode() if patch else ""
        changed = found.deliver(run["id"], text, archive.read_bytes() if archive else b"")
        console.print(f"Изменено файлов: {len(changed)}")
    found.submit(run["id"], run["agent_id"], summary, not unfinished)
    console.print("Сдано.")
    remind_daemon(found)


@app.command(rich_help_panel=SETUP)
def mcp(agent: Annotated[str, typer.Option(help="Агент с типом mcp, от имени которого подключается клиент")]) -> None:
    """Сервер MCP для агентов, которые берут задачи сами. Его запускает клиент MCP."""
    from .mcp_server import create

    found = nexus()
    with found.store.read() as tx:
        row = present(tx, db.agents, agent)
    if row["adapter"] != "mcp":
        raise NexusError("Agent {id} is started by NEXUS and cannot claim tasks itself", id=agent)
    create(found, agent).run("stdio")


@app.command(hidden=True)
def version() -> None:
    """Показать версию."""
    print(__version__)


def show_version(wanted: bool) -> None:
    if wanted:
        print(__version__)
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool, typer.Option("--version", help="Показать версию", callback=show_version, is_eager=True)
    ] = False,
) -> None:
    pass
