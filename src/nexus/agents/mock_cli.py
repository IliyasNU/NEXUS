"""A simulated agent CLI: a real process with scripted behaviour and no model.

It is deliberately ignorant. What to do comes only from `.nexus/context.json` in the current
directory, and how to do it from a recipe that edits the code it finds there. If a handoff
loses a requirement, a decision or a file, this agent cannot make up for it and the
acceptance checks fail. That is what makes it useful as evidence.

Behaviour is a JSON argument:
  recipe     which recipe to use (see RECIPES)
  stop       {"after": n, "how": quota|crash|hang|fail|billing} once n work items are finished
  resets_in  seconds until the simulated quota resets
  delay      pause between steps
  verdicts   review verdicts to give, in order of review round
  lie        report success without doing anything
  silent     never update the progress file
  replies    what to answer in a conversation, by the number of the question
  ledger     file outside the workspace that records every work item done (for tests)
"""

from __future__ import annotations

import json
import os
import re
import signal
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

Context = dict[str, Any]


def emit(kind: str, text: str = "", **data: Any) -> None:
    print(json.dumps({"kind": kind, "text": text, **data}), flush=True)


# -- recipes: how to satisfy one criterion, given the code that is already there ---------------


def replace(path: str, anchor: str, new: str) -> None:
    """Edit existing code. Fails if a previous agent's work is not where it should be."""
    source = Path(path).read_text()
    if anchor not in source:
        raise SystemExit(f"mock agent: expected code is missing in {path}: {anchor!r}")
    Path(path).write_text(source.replace(anchor, new, 1))


def decided(context: Context, pattern: str) -> str | None:
    """Find something a previous agent decided. Only the packet is consulted, never the code."""
    for entry in context["memory"]:
        if match := re.search(pattern, entry["text"]):
            return match.group(1)
    return None


TODO_MAIN = '''"""Command line interface: python3 -m todo [--file PATH] COMMAND [ARGUMENT]"""

import sys

from .store import TaskStore


def run(store, command, argument):
    if command == "add":
        task = store.add(argument)
        return f"added #{task['id']} {task['title']}"
    # more commands go here
    raise ValueError(f"unknown command: {command}")


def main(argv):
    store = TaskStore()
    if argv[:1] == ["repl"]:
        requests = [line.strip().partition(" ") for line in sys.stdin if line.strip()]
    else:
        requests = [(argv[0], " ", " ".join(argv[1:]))]
    status = 0
    for command, _, argument in requests:
        try:
            print(run(store, command, argument))
        except (KeyError, ValueError) as error:
            print(f"error: {error.args[0]}", file=sys.stderr)
            status = 1
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
'''

TODO_STORE = '''"""Task storage."""


class TaskStore:
    def __init__(self):
        self.tasks = []
        self.next_id = 1

    def add(self, title):
        if not title.strip():
            raise ValueError("title is empty")
        task = {"id": self.next_id, "title": title.strip(), "done": False}
        self.next_id += 1
        self.tasks.append(task)
        return task
'''


def todo_add(context: Context) -> str | None:
    Path("todo").mkdir(exist_ok=True)
    Path("todo/__init__.py").write_text("")
    Path("todo/__main__.py").write_text(TODO_MAIN)
    Path("todo/store.py").write_text(TODO_STORE)
    return "Task ids come from a counter in TaskStore and are never reused, also not after deletion."


def todo_list(context: Context) -> str | None:
    replace(
        "todo/__main__.py",
        "    # more commands go here\n",
        '    if command == "list":\n'
        "        lines = [f\"[{'x' if t['done'] else ' '}] #{t['id']} {t['title']}\" for t in store.tasks]\n"
        '        return "\\n".join(lines) or "no tasks"\n'
        "    # more commands go here\n",
    )
    # Decided here, needed only by whoever implements persistence, and not visible in the code.
    return f"Saved files must carry the format marker: {os.environ.get('NEXUS_RUN_ID', 'none')}"


def _with_lookup() -> None:
    if "def find(" not in Path("todo/store.py").read_text():
        with open("todo/store.py", "a") as store:
            store.write(
                "\n    def find(self, argument):\n"
                "        for task in self.tasks:\n"
                "            if str(task['id']) == argument.lstrip('#'):\n"
                "                return task\n"
                "        raise KeyError(f'no such task: {argument}')\n"
            )


def todo_done(context: Context) -> str | None:
    _with_lookup()
    replace(
        "todo/__main__.py",
        "    # more commands go here\n",
        '    if command == "done":\n'
        "        task = store.find(argument)\n"
        '        task["done"] = True\n'
        "        return f\"done #{task['id']} {task['title']}\"\n"
        "    # more commands go here\n",
    )
    return None


def todo_delete(context: Context) -> str | None:
    _with_lookup()
    replace(
        "todo/__main__.py",
        "    # more commands go here\n",
        '    if command == "delete":\n'
        "        task = store.find(argument)\n"
        "        store.tasks.remove(task)\n"
        "        return f\"deleted #{task['id']} {task['title']}\"\n"
        "    # more commands go here\n",
    )
    return None


def todo_persist(context: Context) -> str | None:
    marker = decided(context, r"format marker: (\S+)") or "unknown"
    replace("todo/store.py", '"""Task storage."""\n', '"""Task storage."""\n\nimport json\nimport os\n')
    replace(
        "todo/store.py",
        "    def __init__(self):\n        self.tasks = []\n        self.next_id = 1\n",
        "    def __init__(self, path=None):\n"
        "        self.path = path\n        self.tasks = []\n        self.next_id = 1\n"
        "        if path and os.path.exists(path):\n"
        "            with open(path, encoding='utf-8') as handle:\n"
        "                data = json.load(handle)\n"
        "            self.tasks, self.next_id = data['tasks'], data['next_id']\n"
        "\n    def save(self):\n"
        "        if not self.path:\n            return\n"
        f"        data = {{'format': {marker!r}, 'next_id': self.next_id, 'tasks': self.tasks}}\n"
        "        with open(self.path + '.tmp', 'w', encoding='utf-8') as handle:\n"
        "            json.dump(data, handle)\n"
        "        os.replace(self.path + '.tmp', self.path)\n",
    )
    replace(
        "todo/__main__.py",
        "    store = TaskStore()\n",
        "    path = None\n"
        '    if argv[:1] == ["--file"]:\n'
        "        path, argv = argv[1], argv[2:]\n"
        "    store = TaskStore(path)\n",
    )
    replace("todo/__main__.py", "    return status\n", "    store.save()\n    return status\n")
    return None


TODO: dict[str, Callable[[Context], str | None]] = {
    "add": todo_add, "list": todo_list, "done": todo_done, "delete": todo_delete, "persist": todo_persist,
}  # fmt: skip


def apply_recipe(behaviour: dict[str, Any], context: Context, item: str) -> str | None:
    # "files": {"task key": {"path": "content", or null to delete it}} - for tests with arbitrary graphs
    files = behaviour.get("files", {}).get(context["task"]["key"])
    if files is None and behaviour.get("recipe", "todo") == "todo":
        return TODO[item](context)
    for path, content in (files or {}).items():
        target = Path(path)
        if content is None:
            target.unlink(missing_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    return None


def resolve_conflicts(context: Context) -> None:
    """Keep both sides of every conflict."""
    for path in context["workspace"]["conflicts"]:
        lines = Path(path).read_text().splitlines(keepends=True)
        Path(path).write_text("".join(ln for ln in lines if not re.match(r"(<{7}|={7}|>{7})( |$)", ln)))


# -- the agent loop ----------------------------------------------------------------------------


def write_progress(done: list[str], remaining: list[str], decisions: list[str]) -> None:
    def section(name: str, items: list[str]) -> str:
        return f"## {name}\n" + "".join(f"- {item}\n" for item in items) + "\n"

    Path(".nexus/PROGRESS.md").write_text(
        "# Progress\n\n" + section("Done", done) + section("Remaining", remaining) + section("Decisions", decisions)
    )


def stop(behaviour: dict[str, Any]) -> None:
    how = behaviour["stop"]["how"]
    if how == "quota":
        resets_at = time.time() + behaviour.get("resets_in", 3600)
        emit("quota", windows=[{"name": "five_hour", "used": 1.0, "resets_at": resets_at}])
        emit("limit", "simulated usage limit reached", resets_at=resets_at)
        sys.exit(1)
    if how == "crash":
        os.kill(os.getpid(), signal.SIGKILL)
    if how == "hang":
        time.sleep(3600)
    if how == "billing":
        emit("billing", "simulated switch to paid API usage")
        time.sleep(3600)
    emit("error", "simulated failure")
    sys.exit(1)


def work(behaviour: dict[str, Any], context: Context) -> None:
    items = [c["id"] for c in context["criteria"] if c["status"] != "passed"]
    done = [f"{c['id']}: {c['text']}" for c in context["criteria"] if c["status"] == "passed"]
    decisions: list[str] = []
    halt = behaviour.get("stop")
    if behaviour.get("lie"):
        emit("final", "Everything is implemented and tested.")
        return
    emit("message", f"Remaining according to the packet: {', '.join(items) or 'nothing'}")
    resolve_conflicts(context)
    if halt and halt["after"] == 0:
        stop(behaviour)
    for number, item in enumerate(items, 1):
        emit("tool", f"implement {item}")
        time.sleep(behaviour.get("delay", 0))
        if decision := apply_recipe(behaviour, context, item):
            decisions.append(decision)
        if ledger := behaviour.get("ledger"):
            with open(ledger, "a") as handle:
                handle.write(f"{context['task']['key']}/{item} {os.environ['NEXUS_RUN_ID']}\n")
        done.append(item)
        if not behaviour.get("silent"):
            write_progress(done, items[number:], decisions)
        emit("message", f"Finished {item}.")
        if halt and number == halt["after"]:
            stop(behaviour)
    emit("usage", input_tokens=1000 * len(items), output_tokens=200 * len(items), source="simulated")
    emit("final", f"Implemented: {', '.join(items) or 'nothing was left'}.")


def review(behaviour: dict[str, Any], context: Context) -> None:
    verdicts = behaviour.get("verdicts", ["approve"])
    verdict = verdicts[min(context["review_round"], len(verdicts) - 1)]
    findings = [] if verdict == "approve" else [{"severity": "major", "file": "", "text": "simulated finding"}]
    emit("usage", input_tokens=500, output_tokens=50, source="simulated")
    emit("final", json.dumps({"verdict": verdict, "summary": f"Simulated review: {verdict}", "findings": findings}))


def chat(behaviour: dict[str, Any], context: Context) -> None:
    asked = [m["text"] for m in context["messages"] if m["from"] == "user"]
    replies = behaviour.get("replies") or ["Simulated answer. Messages so far: {count}. The last one: {last}"]
    emit("message", "Looking at the project.")
    emit("tool", "ls")
    time.sleep(behaviour.get("think", 0))
    if (behaviour.get("stop") or {}).get("after") == 0:
        stop(behaviour)
    answer = replies[min(len(asked), len(replies)) - 1]
    answer = answer.replace("{count}", str(len(context["messages"]))).replace("{last}", asked[-1])
    emit("message", answer)
    emit("usage", input_tokens=300, output_tokens=40, source="simulated")
    emit("final", answer)


def main() -> None:
    behaviour = json.loads(sys.argv[1])
    context = json.loads(Path(".nexus/context.json").read_text())
    emit("session", id=f"mock-{os.getpid()}")
    time.sleep(behaviour.get("delay", 0))
    if behaviour["kind"] == "work":
        work(behaviour, context)
    elif behaviour["kind"] == "review":
        review(behaviour, context)
    elif behaviour["kind"] == "chat":
        chat(behaviour, context)
    else:
        emit("final", json.dumps(behaviour["plan"]))


if __name__ == "__main__":
    main()
