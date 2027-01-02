"""Projects, chats, messages and the queue, as the window uses them."""

from __future__ import annotations

import _winapi
import sqlite3
import time

import pytest
from core_lab import Lab, until


def finished(lab: Lab, chat: str) -> list[str]:
    return [e["data"]["outcome"] for e in lab.events(chat) if e["type"] == "turn.finished"]


def working(lab: Lab, chat: str) -> None:
    until(lambda: any(e["type"] == "turn.started" for e in lab.events(chat)), "the agent works")


def test_a_request_starts_at_once_and_is_told_completely(lab: Lab) -> None:
    assert lab.start()
    chat = lab.chat()
    answer = lab.say(chat, "добавь тёмную тему 👍", "now")
    assert answer["state"] == "queued"
    until(lambda: lab.settled(chat), "the answer")
    kinds = [e["type"] for e in lab.events(chat) if e["type"] != "chat.changed"]
    assert [k for k in kinds if k != "message.state"] == [
        "message.added", "turn.started", "turn.status", "text.done", "tool.started", "tool.finished", "turn.finished",
    ]  # fmt: skip
    done = next(e for e in lab.events(chat) if e["type"] == "text.done")
    assert done["data"]["text"] == "Понял: добавь тёмную тему 👍 👍 готово."
    assert lab.state(chat)["title"] == "добавь тёмную тему 👍"


def test_the_queue_goes_out_one_by_one_and_in_order(lab: Lab) -> None:
    assert lab.start()
    chat = lab.chat()
    for text in ("раз", "два", "три"):
        lab.say(chat, text)
    until(lambda: lab.settled(chat), "all answers")
    order = [e["type"] for e in lab.events(chat) if e["type"] in ("turn.started", "turn.finished")]
    assert order == ["turn.started", "turn.finished"] * 3
    assert [t["text"] for t in lab.taken()] == ["раз", "два", "три"]


def test_now_goes_into_the_running_work_and_past_the_queue(lab: Lab) -> None:
    assert lab.start()
    chat = lab.chat(agent="codex")  # native
    lab.say(chat, "работа [hang]", "now")
    working(lab, chat)
    lab.say(chat, "потом", "queue")
    lab.say(chat, "кнопки не трогай", "now")
    until(lambda: len(lab.taken()) == 2, "the message arrives")
    until(lambda: [m["how"] for m in lab.messages(chat).values()] == ["next_turn", None, "steered"], "it is delivered")
    assert finished(lab, chat) == []
    lab.call("POST", f"/api/chats/{chat}/stop")


@pytest.mark.parametrize("steer", ["after_turn", "none"])
def test_now_is_refused_openly_by_an_agent_that_cannot(lab: Lab, steer: str) -> None:
    assert lab.start("--fake-steer", steer)
    chat = lab.chat(agent="claude")
    lab.say(chat, "работа [hang]", "now")
    working(lab, chat)
    refused = lab.say(chat, "кнопки не трогай", "now", status=409)
    assert refused["error"]["code"] == "cannot_steer"
    assert len(lab.messages(chat)) == 1, "the text stays with the user"
    lab.say(chat, "кнопки не трогай", "queue")
    lab.call("POST", f"/api/chats/{chat}/stop")
    lab.call("POST", f"/api/chats/{chat}/continue")
    until(lambda: lab.settled(chat), "it goes out after the stop")
    assert finished(lab, chat) == ["stopped", "completed"]


@pytest.mark.parametrize(("word", "outcome"), [("fail", "failed"), ("limit", "limit"), ("die", "interrupted")])
def test_after_trouble_the_queue_waits_for_the_user(lab: Lab, word: str, outcome: str) -> None:
    assert lab.start()
    chat = lab.chat()
    lab.say(chat, f"работа [{word}]")
    lab.say(chat, "потом")
    until(lambda: finished(lab, chat) == [outcome], "the trouble")
    assert lab.state(chat)["state"] == ("limit" if word == "limit" else "idle")
    lab.say(chat, "ещё позже")
    lab.say(chat, "сначала это", "now")
    until(lambda: len(finished(lab, chat)) == 2, "a new request does not wait")
    time.sleep(0.3)  # nothing may follow
    assert [m["state"] for m in lab.messages(chat).values()] == ["delivered", "queued", "queued", "delivered"]
    lab.call("POST", f"/api/chats/{chat}/continue")
    until(lambda: lab.settled(chat), "the queue goes on")
    assert [t["text"] for t in lab.taken()][1:] == ["сначала это", "потом", "ещё позже"]


def test_half_a_text_is_kept_when_the_agent_is_stopped(lab: Lab) -> None:
    assert lab.start()
    chat = lab.chat()
    lab.say(chat, "длинный ответ [delay=1]", "now")
    with lab.stream(0) as events:
        next(e for e in events if e["type"] == "text.delta")
    lab.call("POST", f"/api/chats/{chat}/stop")
    assert finished(lab, chat) == ["stopped"]
    assert [e["data"]["text"][:5] for e in lab.events(chat) if e["type"] == "text.done"] == ["Понял"]


def test_two_chats_in_one_folder_take_turns(lab: Lab) -> None:
    assert lab.start()
    outer, inner, other = lab.chat("сайт"), lab.chat("сайт/web"), lab.chat("сайт 2")
    lab.say(outer, "работа [hang]")
    working(lab, outer)
    lab.say(inner, "внутри")
    lab.say(other, "рядом")
    until(lambda: lab.settled(other), "another folder is free")
    until(lambda: lab.state(inner)["state"] == "waiting", "the inner folder waits")
    assert lab.state(inner)["waits_for"] == outer
    assert finished(lab, inner) == []
    lab.call("POST", f"/api/chats/{outer}/stop")
    until(lambda: lab.settled(inner), "it goes on by itself")
    assert lab.state(inner)["waits_for"] is None


def test_the_same_message_twice_is_one(lab: Lab) -> None:
    assert lab.start()
    chat = lab.chat()
    first = lab.say(chat, "раз", client_id="a")
    assert lab.say(chat, "раз", client_id="a")["message_id"] == first["message_id"]
    until(lambda: lab.settled(chat), "the answer")
    assert lab.say(chat, "раз", client_id="a") == {**first, "state": "delivered"}
    assert len(lab.taken()) == 1


def test_a_queued_message_can_be_taken_back(lab: Lab) -> None:
    assert lab.start()
    chat = lab.chat()
    sent = lab.say(chat, "работа [hang]")["message_id"]
    working(lab, chat)
    queued = lab.say(chat, "потом")["message_id"]
    lab.call("DELETE", f"/api/chats/{chat}/messages/{queued}")
    assert lab.call("DELETE", f"/api/chats/{chat}/messages/{sent}", 409)["error"]["code"] == "message_sent"
    lab.call("POST", f"/api/chats/{chat}/stop")
    lab.call("POST", f"/api/chats/{chat}/continue")
    assert [m["state"] for m in lab.messages(chat).values()] == ["delivered", "removed"]


def test_an_untrusted_project_starts_nothing(lab: Lab) -> None:
    assert lab.start()
    (lab.home / "чужой").mkdir()
    project = lab.call("POST", "/api/projects", path=str(lab.home / "чужой"))
    assert project["trusted"] is False
    chat = lab.call("POST", "/api/chats", project_id=project["id"], agent="codex")["id"]
    assert lab.say(chat, "привет", status=409)["error"]["code"] == "project_untrusted"
    assert list((lab.data / "runs").iterdir()) == []


def test_which_folders_can_be_projects(lab: Lab) -> None:
    assert lab.start()
    folder = lab.home / "Проект"
    folder.mkdir()
    (folder / "файл").write_text("x")
    _winapi.CreateJunction(str(folder), str(lab.home / "ссылка"))
    one = lab.call("POST", "/api/projects", path=str(folder))
    for same in (
        str(folder).upper(),
        str(folder) + "\\",
        rf"\\?\{folder}",
        str(folder / ".." / "проект"),
        str(lab.home / "ссылка"),
    ):
        assert lab.call("POST", "/api/projects", path=same)["id"] == one["id"], same
    for path, status in (
        ("C:\\", 422), (str(lab.home.home()), 422), (str(lab.data), 422), (str(folder / "нет"), 404),
        (str(folder / "файл"), 422), ("проект", 422),
    ):  # fmt: skip
        lab.call("POST", "/api/projects", status, path=path)


def test_the_bin(lab: Lab) -> None:
    assert lab.start()
    chat = lab.chat()
    lab.say(chat, "работа [hang]")
    working(lab, chat)
    lab.say(chat, "потом")
    assert lab.call("DELETE", f"/api/chats/{chat}", 409)["error"]["code"] == "chat_busy"
    lab.call("POST", f"/api/chats/{chat}/stop")
    before = lab.messages(chat)
    lab.call("DELETE", f"/api/chats/{chat}")
    assert lab.say(chat, "эй", status=409)["error"]["code"] == "chat_deleted"
    lab.kill()
    assert lab.start()
    assert lab.state(chat)["deleted_at"] and lab.state(chat)["purge_at"]
    lab.call("POST", f"/api/chats/{chat}/restore")
    assert lab.messages(chat) == before
    lab.call("POST", f"/api/chats/{chat}/continue")
    until(lambda: lab.settled(chat), "the chat is complete again, with its queue")

    other = lab.chat()
    lab.call("DELETE", f"/api/chats/{chat}")
    lab.kill()
    database = sqlite3.connect(lab.data / "nexus2.db")
    database.execute("UPDATE chats SET purge_at = '2000-01-01T00:00:00.000Z' WHERE id = ?", (chat,))
    database.commit()
    database.close()
    assert lab.start()
    assert [c["id"] for c in lab.call("GET", "/api/state")["chats"]] == [other]
    assert list((lab.data / "runs").iterdir()) == []


def test_the_journal_cannot_be_rewritten(lab: Lab) -> None:
    assert lab.start()
    lab.chat()
    lab.kill()
    database = sqlite3.connect(lab.data / "nexus2.db")
    for sql in ("UPDATE events SET data = '{}'", "DELETE FROM events"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            database.execute(sql)
    database.close()


def test_changes_of_a_chat(lab: Lab) -> None:
    assert lab.start()
    chat = lab.chat()
    lab.call("PATCH", f"/api/chats/{chat}", agent="claude", title="  Тёмная   тема ")
    lab.call("PUT", f"/api/chats/{chat}/auto-continue", on=True, share=0.3)
    lab.call("PUT", f"/api/chats/{chat}/auto-continue", 422, on=True, share=7)
    state = lab.state(chat)
    assert (state["agent"], state["title"]) == ("claude", "Тёмная тема")
    assert state["auto_continue"] == {"on": True, "share": 0.3}
    lab.say(chat, "привет")
    assert lab.call("PATCH", f"/api/chats/{chat}", 409, agent="codex")["error"]["code"] == "use_switch"
    until(lambda: lab.settled(chat), "the answer")
    shown = [e["data"] for e in lab.events(chat) if e["type"] == "chat.changed"]
    assert shown[-1] == lab.state(chat), "the window knows the chat from the journal alone"


def test_a_session_goes_on_instead_of_reading_everything_again(lab: Lab) -> None:
    """А7"""
    assert lab.start()
    chat = lab.chat()
    for text in ("раз", "два"):
        lab.say(chat, text)
        until(lambda: lab.settled(chat), "the answer")
    assert len(list((lab.data / "runs").iterdir())) == 1
    assert [t["text"] for t in lab.taken()] == ["раз", "два"], "the agent gets the new message and nothing else"
