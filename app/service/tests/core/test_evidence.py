"""Р6 and А5: what counts as proof, and that the card stays small whatever a chat has become."""

from __future__ import annotations

import pytest

from nexus2.core.evidence import CARD_LIMIT, card, clean, proof, text_of, tokens
from nexus2.core.rules import is_check
from nexus2.core.store import Store


@pytest.fixture
def tx(tmp_path):
    store = Store(tmp_path / "x.db")
    with store.write() as tx:
        tx.run("INSERT INTO projects (id, name, path, path_key, created_at) VALUES ('p', 'p', 'C:/p', 'p', '')")
        tx.run("INSERT INTO chats (id, project_id, agent, created_at, updated_at) VALUES ('c', 'p', 'claude', '', '')")
        yield tx
    store.close()


def event(tx, type: str, turn: str | None = "t", **data) -> None:
    tx.event(type, data, chat_id="c", turn_id=turn)


def command(tx, text: str, code: int, output: str = "", turn: str = "t") -> None:
    number = str(tx.value("SELECT count(*) FROM events"))
    event(tx, "tool.started", turn, tool_id=number, kind="command", command=text, shell="bash")
    event(tx, "tool.finished", turn, tool_id=number, ok=code == 0, exit_code=code, output=output)


def test_proof(tx):
    assert proof(tx, "c", "t", []) == {"checks": [], "unverified": []}
    command(tx, "ls", 0)
    assert proof(tx, "c", "t", ["a.py"])["unverified"] == ["Файлы изменены, но ни одна проверка не запускалась"]
    command(tx, "pytest -q", 1)
    found = proof(tx, "c", "t", ["a.py"])
    assert found == {"checks": [{"command": "pytest -q", "exit_code": 1}], "unverified": ["Не прошло: pytest -q"]}
    command(tx, "pytest -q", 0)
    assert proof(tx, "c", "t", ["a.py"]) == {"checks": [{"command": "pytest -q", "exit_code": 0}], "unverified": []}
    event(tx, "file.changed", path="a.py", added=1, deleted=0)
    assert proof(tx, "c", "t", ["a.py"])["unverified"] == ["После последней проверки менялись: a.py"]


@pytest.mark.parametrize("text", ["pytest", "cd app && npm test", "CI=1 npm run test:unit", "uv run pytest -q", "python -m unittest",
                                  "cargo test", "npx tsc --noEmit", "make"])  # fmt: skip
def test_what_is_a_check(text):
    assert is_check(text, True)


@pytest.mark.parametrize(
    "text", ["ls", "echo pytest", "cat test.py", "npm run dev", "git commit -m test", "python app.py", "$(pytest)"]
)
def test_what_is_none(text):
    assert not is_check(text, True)


def test_a_card_stays_small_and_keeps_what_matters(tx):
    event(tx, "message.added", None, message_id="m0", text="Главная цель. " + "ы" * 30_000)
    for number in range(400):
        event(tx, "message.added", None, message_id=f"m{number + 1}", text=f"Указание {number} " + "текст " * 100)
        event(tx, "text.done", f"t{number}", block_id="b", text="Сделал " + "много " * 200)
        command(tx, f"python step{number}.py", 1, "ошибка " * 50, f"t{number}")
        event(tx, "turn.finished", f"t{number}", outcome="completed", files=[f"src/файл{number}.py"], summary="")
    event(tx, "plan.updated", items=[{"text": "первое", "state": "done"}, {"text": "второе", "state": "pending"}])
    found = card(tx, "c")
    assert found["tokens"] <= CARD_LIMIT and tokens(text_of(found, "claude")) == found["tokens"]
    assert found["goal"].startswith("Главная цель") and found["next_step"] == "второе"
    assert found["instructions"][-1].startswith("Указание 399")  # the newest stay
    assert found["files"][-1] == "src/файл399.py" and any("Не поместилось" in x for x in found["not_transferred"])


def test_what_the_window_sends_back_is_checked(tx):
    found = clean(
        {"goal": "x" * 100_000, "instructions": ["y" * 9000] * 500, "plan": "bad", "files": None, "next_step": 5}
    )
    assert found["tokens"] <= CARD_LIMIT and found["plan"] == [] and found["next_step"] == "5"


def test_refused_and_withdrawn_things(tx):
    event(tx, "message.added", None, message_id="a", text="Цель")
    event(tx, "message.added", None, message_id="b", text="Передумал")
    event(tx, "message.state", None, message_id="b", state="removed")
    event(tx, "permission.asked", permission_id="p", command="rm -rf build")
    event(tx, "permission.answered", permission_id="p", answer="no", by="user")
    found = card(tx, "c")
    assert found["instructions"] == [] and found["failed_attempts"] == ["Пользователь не разрешил: rm -rf build"]
    assert found["next_step"] == ""  # not invented


def test_an_old_database_is_copied_and_brought_up_to_date(tmp_path):
    import sqlite3

    from nexus2.core import store as module

    old = sqlite3.connect(tmp_path / "nexus2.db")
    old.executescript(f"BEGIN; {module.SCHEMA} PRAGMA user_version = 1; COMMIT;")
    old.execute("INSERT INTO events (at, type, data) VALUES ('', 'notice', '{\"text\": \"старое\"}')")
    old.commit()
    old.close()
    store = Store(tmp_path / "nexus2.db")
    assert store.events_after(0, 10)[0]["data"] == {"text": "старое"}
    assert store.read.value("PRAGMA user_version") == module.SCHEMA_VERSION
    store.read.all("SELECT prefix FROM messages")
    store.close()
    copy = sqlite3.connect(tmp_path / "nexus2.v1.bak")
    assert copy.execute("SELECT count(*) FROM events").fetchone() == (1,)
    copy.close()
    Store(tmp_path / "nexus2.db").close()
