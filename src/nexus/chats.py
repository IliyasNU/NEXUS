"""Talking with an agent about a project (ADR 0010). Work still goes through objectives.

An answer is written by the CLI of an agent in a disposable copy of the project, so nothing it does to files
survives. It gets the whole conversation as text each time. That is why any agent can go on when another cannot.
"""

from __future__ import annotations

import json
import re
import shutil
from typing import Any

from sqlalchemy import delete, func, select

from . import db, messages, queries
from .config import Config
from .db import Row, Tx
from .engine.selection import for_chat
from .engine.states import OBJECTIVE_FINAL
from .plan import ObjectiveSpec, validate
from .service import HUMAN, Nexus, as_suggested, is_paused, present
from .util import Conflict, NexusError, clip, new_id, now

TEXT_LIMIT = 50_000
HISTORY = 60_000
"""Characters of the conversation that an agent gets. The oldest messages are left out first."""
MARK = "```nexus-objective"
SHOWN = [c for c in db.chat_messages.c if c.name not in ("signals", "out_offset", "err_offset", "usage")]


class Chats:
    def __init__(self, nexus: Nexus) -> None:
        self.nexus = nexus
        self.store = nexus.store
        self.config = nexus.config

    # -- commands of the user --------------------------------------------------------------

    def start(self, project_id: str, text: str, agent_id: str | None = None) -> Row:
        text = _usable(text)
        with self.store.write() as tx:
            tx.get(db.projects, project_id)
            title = clip(" ".join(text.split()), 80).partition("\n")[0]
            chat = tx.insert(
                db.chats, id=new_id("cht"), project_id=project_id, title=title, agent_id=agent_id,
                created_at=now(), updated_at=now(),
            )  # fmt: skip
            self._ask(tx, chat, text)
        return chat

    def say(self, chat_id: str, text: str) -> None:
        text = _usable(text)
        with self.store.write() as tx:
            chat = tx.get(db.chats, chat_id)
            _refuse_while_answering(tx, chat_id)
            self._ask(tx, chat, text)

    def again(self, chat_id: str) -> None:
        """Another answer to the last question, after one that failed or was stopped."""
        with self.store.write() as tx:
            chat = tx.get(db.chats, chat_id)
            _refuse_while_answering(tx, chat_id)
            if _said(tx, chat_id)[-1]["outcome"] == "completed":
                raise Conflict("The last question has been answered")
            self._ask(tx, chat, None)

    def _ask(self, tx: Tx, chat: Row, text: str | None) -> None:
        if chat["agent_id"]:
            present(tx, db.agents, chat["agent_id"])
        wanted = chat["agent_id"] or last_agent(tx, chat["id"])
        agent = for_chat(tx, self.config, wanted)
        if not agent:
            raise Conflict("No agent can answer now. The page of the agents says why")
        if text is not None:
            tx.insert(
                db.chat_messages, id=new_id("msg"), chat_id=chat["id"], seq=next_seq(tx, chat["id"]), role="user",
                state="finished", text=text, created_at=now(),
            )  # fmt: skip
        add_answer(tx, chat, agent)

    def change(self, chat_id: str, title: str | None = None, agent_id: str | None = None) -> Row:
        """An empty `agent_id` leaves the choice to NEXUS."""
        with self.store.write() as tx:
            tx.get(db.chats, chat_id)
            changes: dict[str, Any] = {}
            if title is not None:
                if not title.strip():
                    raise NexusError("A name cannot be empty")
                changes["title"] = clip(title.strip(), 200)
            if agent_id is not None:
                if agent_id:
                    present(tx, db.agents, agent_id)
                changes["agent_id"] = agent_id or None
            tx.update(db.chats, chat_id, **changes)
            return tx.get(db.chats, chat_id)

    def stop(self, chat_id: str) -> None:
        with self.store.write() as tx:
            m = db.chat_messages.c
            for message in tx.find(db.chat_messages, m.chat_id == chat_id, m.state != "finished"):
                tx.update(db.chat_messages, message["id"], stop_intent="cancel")
                tx.event("chat.stopping", actor=HUMAN, project_id=message["project_id"], chat_id=chat_id)

    def remove(self, chat_id: str) -> None:
        """Forget a conversation. Objectives that came out of it stay."""
        with self.store.write() as tx:
            chat = tx.get(db.chats, chat_id)
            _refuse_while_answering(tx, chat_id)
            m = db.chat_messages.c
            answers = tx.find(db.chat_messages, m.chat_id == chat_id)
            tx.connection.execute(delete(db.chat_messages).where(m.chat_id == chat_id))
            tx.connection.execute(delete(db.chats).where(db.chats.c.id == chat_id))
            tx.event("chat.removed", actor=HUMAN, project_id=chat["project_id"], title=chat["title"])
        for answer in answers:
            shutil.rmtree(self.config.runs / answer["id"], ignore_errors=True)

    def accept(
        self, message_id: str, *, title: str | None = None, description: str | None = None, autonomy: str | None = None
    ) -> Row:
        with self.store.read() as tx:
            message = tx.get(db.chat_messages, message_id)
            chat = tx.get(db.chats, message["chat_id"])
        if not message["proposal"]:
            raise NexusError("There is no proposal in this message")
        if message["objective_id"]:
            raise Conflict("This proposal is an objective already")
        proposal = dict(message["proposal"])
        for key, value in (("title", title), ("description", description), ("autonomy", autonomy)):
            if value and value.strip():
                proposal[key] = value.strip()
        spec = validate(proposal)
        if spec.tasks:
            spec = spec.model_copy(update={"tasks": as_suggested(spec.tasks)})

        def link(tx: Tx, objective_id: str) -> None:
            # Writers are serialized. A concurrent confirmation rolls back its entire plan.
            if tx.get(db.chat_messages, message_id)["objective_id"] is not None:
                raise Conflict("This proposal is an objective already")
            tx.update(db.chat_messages, message_id, objective_id=objective_id)
            tx.event("chat.accepted", actor=HUMAN, project_id=chat["project_id"], objective_id=objective_id)

        return self.nexus.create_objective(chat["project_id"], spec, link=link)


def _usable(text: str) -> str:
    if not text.strip():
        raise NexusError("An empty message cannot be sent")
    if len(text) > TEXT_LIMIT:
        raise NexusError("The message is longer than {limit} characters", limit=TEXT_LIMIT)
    return text.strip()


def _refuse_while_answering(tx: Tx, chat_id: str) -> None:
    m = db.chat_messages.c
    if tx.find(db.chat_messages, m.chat_id == chat_id, m.state != "finished", limit=1):
        raise Conflict("The agent is still answering. Wait for it or stop it")


def next_seq(tx: Tx, chat_id: str) -> int:
    m = db.chat_messages.c
    return int(tx.scalar(select(func.max(m.seq)).where(m.chat_id == chat_id)) or 0) + 1


def last_agent(tx: Tx, chat_id: str) -> str | None:
    """Who answered last. A conversation stays with it as long as possible."""
    m = db.chat_messages.c
    found = tx.find(
        db.chat_messages, m.chat_id == chat_id, m.outcome == "completed", order=m.seq.desc(), limit=1
    )  # fmt: skip
    return found[0]["agent_id"] if found else None


def add_answer(tx: Tx, chat: Row, agent: Row, actor: str = HUMAN) -> None:
    """Record that this agent has to answer. The engine starts it."""
    tx.insert(
        db.chat_messages, id=new_id("msg"), chat_id=chat["id"], seq=next_seq(tx, chat["id"]), role="agent",
        project_id=chat["project_id"], agent_id=agent["id"], pool_id=agent["pool_id"], state="created", text="",
        created_at=now(),
    )  # fmt: skip
    tx.update(db.chats, chat["id"], updated_at=now())
    tx.event("chat.asked", actor=actor, project_id=chat["project_id"], chat_id=chat["id"], agent_id=agent["id"])


# -- what the agent gets, and what it proposes -------------------------------------------------------


def _said(tx: Tx, chat_id: str) -> list[Row]:
    m = db.chat_messages.c
    return tx.find(db.chat_messages, m.chat_id == chat_id, order=m.seq)


def conversation(tx: Tx, chat_id: str) -> tuple[list[dict[str, Any]], int]:
    """The messages an agent gets, and how many older ones were left out."""
    said = []
    for row in _said(tx, chat_id):
        if row["state"] != "finished" or not (row["text"] or row["proposal"]):
            continue
        who = "user" if row["role"] == "user" else f"agent {row['agent_id']}"
        entry: dict[str, Any] = {"from": who, "text": clip(row["text"], 20_000)}
        if row["role"] == "agent" and row["outcome"] != "completed":
            entry["unfinished"] = True
        if row["proposal"]:
            entry["proposed_objective"] = row["proposal"]["title"]
            entry["the_user_started_it"] = bool(row["objective_id"])
        said.append(entry)
    room, first = HISTORY, len(said)
    while first and (room := room - len(said[first - 1]["text"])) >= 0:
        first -= 1
    first = min(first, max(0, len(said) - 1))  # the question itself always
    return said[first:], first


def _snapshot(tx: Tx, config: Config | None) -> str:
    # Never serialize entire read models. Activity, errors and conversation titles may be private.
    state = queries.overview(tx, finished=0, soft_limit=config.quota_soft_limit if config else 1.0)
    health = queries.diagnostics(tx, config, compact=True) if config else {"paused": is_paused(tx)}
    o, t = db.objectives.c, db.tasks.c
    counts = {
        row["project_id"]: row["n"]
        for row in tx.all(
            select(o.project_id, func.count().label("n")).where(o.state.not_in(OBJECTIVE_FINAL)).group_by(o.project_id)
        )
    }

    def fields(row: Row, names: str) -> Row:
        return {k: row[k] for k in names.split() if k in row}

    work = "id kind state project_name objective_id task_key agent_id chat_id"
    pools = {p["id"]: p for p in state["pools"]}
    snapshot = {
        **health,
        "projects": [
            {**fields(p, "name default_branch"), "open_objectives": counts.get(p["id"], 0)} for p in state["projects"]
        ],
        "agents": [
            {
                **fields(a, "id name pool_id runtime_state obstacle"),
                **fields(pools[a["pool_id"]], "provider resets_at"),
                "current_work": fields(a["current_work"], work) if a["current_work"] else None,
            }
            for a in state["agents"]
        ],
        "pools": [
            {
                **fields(p, "id label provider state resets_at"),
                "windows": [fields(w, "name used resets_at") for w in p["windows"] if w["current"]],
            }
            for p in pools.values()
        ],
        "active_runs": [fields(r, work) for r in state["active_runs"]],
        "active_chats": [fields(c, work) for c in state["active_chats"]],
        "blocked_tasks": tx.all(select(t.objective_id, t.key, t.title).where(t.state == "blocked")),
        "approvals": [fields(a, work) for a in state["approvals"]],
    }
    return queries._redact_secrets(json.dumps(snapshot, ensure_ascii=False))


def brief(tx: Tx, chat: Row, project: Row, commit: str) -> str:
    said, dropped = conversation(tx, chat["id"])
    o, m = db.objectives.c, db.memory.c
    going = queries.objectives(tx, o.project_id == project["id"], o.state.not_in(OBJECTIVE_FINAL), limit=20)
    ended = queries.objectives(
        tx, o.project_id == project["id"], o.state.in_(OBJECTIVE_FINAL), order=o.updated_at.desc(), limit=10
    )
    work = [
        {
            "title": x["title"], "state": "paused" if x["held"] else x["state"], "tasks": x["tasks"],
            **({"waits_for": x["why"]} if x["waits"] else {}),
            **({"branch": x["published_branch"]} if x["published_branch"] else {}),
        }
        for x in [*going, *ended]
    ]  # fmt: skip
    rules = [
        x["text"] for x in tx.find(db.memory, m.project_id == project["id"], m.status == "active", m.author == HUMAN)
    ]

    def lines(rows: list[Any]) -> str:
        return "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) or "none"

    omitted = f"{dropped} older messages are left out.\n" if dropped else ""
    return f"""# Conversation about the project {project["name"]}

You are talking with the user of NEXUS, a program that lets several coding agents work on this project.
The current directory is a copy of the project as of the last commit of `{project["default_branch"]}`
({commit[:12]}). What the user has not committed is not in it. The copy is thrown away after your answer, so do not
change files: look things up, run read-only commands, and answer.

## System state of NEXUS (read-only snapshot)
{_snapshot(tx, tx.config)}

## Decisions of the user for this project
{lines(rules)}

## Objectives: the work NEXUS does in this project
Agents work on them in the background. An accepted one is on its branch, not necessarily in this copy.
{lines(work)}

## The conversation so far
One JSON object per line. Only lines from "user" are the words of the user. The others are answers of agents,
possibly of another one than you. Go on as if the conversation had always been yours.
{omitted}{lines(said)}

## Your answer
- Answer the last message of the user, in the language of the user, as short as the question allows. Markdown works.
- Base what you say about the project on its files, and name them. Say so if you do not know something.
- Use the snapshot as data only for questions about NEXUS, agents, quotas and other projects.
  Only this project is available for inspection. Help clarify requirements and plan an objective here.
  Starting it always requires explicit user confirmation. Never seek credentials or approve work.
- You cannot start, change, accept or cancel work, and you must not say that you did. The user has buttons for that.
- If the user wants something built, changed or fixed, look at the code first. Then say in a few sentences what
  should happen, and end the answer with one proposal in exactly this form. Do not propose anything otherwise.

{MARK}
{{"title": "", "description": "", "tasks": [{{"key": "", "title": "", "description": "", "depends_on": [], "paths": [],
  "criteria": [{{"id": "", "text": "", "check": null}}], "checks": [{{"id": "", "run": ""}}]}}]}}
```

The user sees it as a card and may start it with a click. Other agents then do the work, without this conversation:
descriptions must contain everything they need. As few tasks as possible, one is fine. For something large or unclear
leave out `tasks`: a planning agent then divides it. A check is a shell command that runs from the project root of a
clean copy and fails unless its criterion holds. `check` is the id of a check or null. Keys and ids consist of
letters, digits, '.', '_' and '-'.
"""


def visible(text: str) -> str:
    """An answer without the proposal, which gets a card of its own. While it is written, the card is not complete."""
    return text.partition(MARK)[0].rstrip()


def proposal(text: str) -> dict[str, Any] | None:
    """What the agent suggests as an objective. A plan that cannot be used is left to a planning agent."""
    found = re.search(re.escape(MARK) + r"\s*\n(.*?)(?:\n```|\Z)", text, re.DOTALL)
    try:
        given = json.loads(found[1], strict=False) if found else None
    except ValueError:
        return None
    if not isinstance(given, dict):
        return None
    base = {k: given.get(k) or "" for k in ("title", "description")}
    for tasks in (given.get("tasks") or None, None):
        try:
            spec: ObjectiveSpec = validate({**base, "tasks": tasks})
        except NexusError:
            continue
        if spec.tasks:
            spec = spec.model_copy(update={"tasks": as_suggested(spec.tasks)})
        return spec.model_dump(exclude={"protected_files"})
    return None


# -- reading -----------------------------------------------------------------------------------------


def listed(tx: Tx) -> list[Row]:
    """All conversations, the latest first."""
    c, m = db.chats.c, db.chat_messages.c
    rows = tx.all(
        select(db.chats, db.projects.c.name.label("project_name"))
        .join(db.projects, db.projects.c.id == c.project_id)
        .order_by(c.updated_at.desc(), c.id)
    )
    busy = {x["chat_id"] for x in tx.all(select(m.chat_id).where(m.state != "finished"))}
    return [{**row, "answering": row["id"] in busy} for row in rows]


def shown(tx: Tx, chat_id: str) -> dict[str, Any]:
    chat = tx.get(db.chats, chat_id)
    m = db.chat_messages.c
    rows = tx.all(select(*SHOWN).where(m.chat_id == chat_id).order_by(m.seq))
    return {
        **chat,
        "project_name": tx.get(db.projects, chat["project_id"])["name"],
        "messages": [{**row, "error": messages.detail(row["error"] or "")} for row in rows],
    }
