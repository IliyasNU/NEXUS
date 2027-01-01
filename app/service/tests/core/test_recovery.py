"""The service dies at any moment: the chat and the queue are whole, and nothing has happened twice."""

from __future__ import annotations

import random
import time
import uuid
from collections import Counter

import httpx
import pytest
from core_lab import Lab, until

from nexus2.core.faults import POINTS

TEXTS = [f"задача {i} [steps=2]" for i in range(4)]


def send_until_answered(lab: Lab, chat: str, text: str, mode: str) -> None:
    """A window that sees the connection break sends the message again with the same `client_id`."""
    client_id = uuid.uuid4().hex
    for _ in range(3):
        try:
            lab.say(chat, text, mode, client_id=client_id)
            return
        except httpx.TransportError:
            lab.revive()
    raise AssertionError("the service dies without a reason")


def check_whole(lab: Lab, chat: str, texts: list[str]) -> None:
    messages = lab.messages(chat)
    assert [m["text"] for m in messages.values()] == texts
    assert {m["state"] for m in messages.values()} == {"delivered"}, messages
    taken = lab.taken()
    assert [t["text"] for t in taken if t["how"] != "steered"] == [
        m["text"] for m in messages.values() if m["how"] != "steered"
    ], "the order of the queue"
    assert sorted(t["message_id"] for t in taken) == sorted(messages), "each message exactly once"

    events = lab.events(chat)
    assert [e["seq"] for e in events] == sorted({e["seq"] for e in events})
    turns = {t["turn_id"] for t in taken if t["how"] != "steered"}
    for kind in ("turn.started", "turn.finished"):
        assert Counter(e["turn_id"] for e in events if e["type"] == kind) == dict.fromkeys(turns, 1), kind
    blocks = Counter(e["data"]["block_id"] for e in events if e["type"] == "text.done")
    tools = Counter(e["data"]["tool_id"] for e in events if e["type"] == "tool.finished")
    assert set(blocks.values()) | set(tools.values()) == {1}
    assert len(tools) == 2 * len(turns)


@pytest.mark.parametrize(
    ("point", "visit"),
    [
        (point, visit)
        for point in POINTS
        if point != "stop.recorded"  # below
        for visit in ((1,) if point.startswith("run.") else (1, 3))  # one run serves the whole chat
    ],
)
def test_dies_at_every_point(lab: Lab, point: str, visit: int) -> None:
    assert lab.start()
    chat = lab.chat()
    lab.kill()
    assert lab.start(NEXUS2_FAULT=f"{point}:{visit}")
    for text in TEXTS:
        send_until_answered(lab, chat, text, "queue")

    def done() -> bool:
        try:
            return lab.settled(chat)
        except httpx.TransportError:
            lab.revive()
            return False

    until(done, "all messages are answered")
    assert lab.deaths == 1, "the fault was never reached"
    check_whole(lab, chat, TEXTS)


def test_dies_at_random_moments(lab: Lab) -> None:
    dice = random.Random(7)
    assert lab.start()
    chat = lab.chat()
    texts = []
    for i in range(12):
        text, mode = f"шаг {i} [steps=2] [delay=0.01]", dice.choice(["queue", "queue", "now"])
        send_until_answered(lab, chat, text, mode)
        texts.append(text)
        time.sleep(dice.random() * 0.15)
        if i % 2:
            lab.kill()
            assert lab.start()
    until(lambda: lab.settled(chat), "all messages are answered", 40)
    messages, taken = lab.messages(chat), lab.taken()
    assert [m["text"] for m in messages.values()] == texts
    assert {m["state"] for m in messages.values()} == {"delivered"}
    assert sorted(t["message_id"] for t in taken) == sorted(messages)
    events = lab.events(chat)
    finished = Counter(e["turn_id"] for e in events if e["type"] == "turn.finished")
    assert finished == dict.fromkeys({t["turn_id"] for t in taken if t["how"] != "steered"}, 1)


def test_a_stop_survives_a_crash(lab: Lab) -> None:
    assert lab.start(NEXUS2_FAULT="stop.recorded")
    chat = lab.chat()
    lab.say(chat, "долгая работа [hang]")
    lab.say(chat, "потом")
    until(lambda: any(e["type"] == "tool.finished" for e in lab.events(chat)), "the agent works")
    with pytest.raises(httpx.TransportError):
        lab.call("POST", f"/api/chats/{chat}/stop")
    lab.kill()
    assert lab.start()
    until(lambda: lab.state(chat)["state"] == "idle", "the stop is carried out")
    assert [e["data"]["outcome"] for e in lab.events(chat) if e["type"] == "turn.finished"] == ["stopped"]
    assert [m["state"] for m in lab.messages(chat).values()] == ["delivered", "queued"]
    lab.call("POST", f"/api/chats/{chat}/continue")
    until(lambda: lab.settled(chat), "the queue goes on")
    assert len(lab.taken()) == 2


def test_the_history_of_the_agent_is_lost(lab: Lab) -> None:
    """С1: the chat does not need the files of the agent."""
    assert lab.start()
    chat = lab.chat()
    lab.say(chat, "первое")
    until(lambda: lab.settled(chat), "the first answer")
    lab.say(chat, "второе [hang]")
    until(lambda: lab.state(chat)["state"] == "working" and len(lab.taken()) == 2, "the second turn")
    until(lambda: sum(e["type"] == "tool.finished" for e in lab.events(chat)) == 2, "the second turn is under way")
    before = lab.events(chat)
    lab.kill()
    for file in (lab.data / "runs").glob("*/fake.jsonl"):
        file.write_bytes(b"\x00rubbish\n")
    assert lab.start()
    until(lambda: lab.state(chat)["state"] == "idle", "the lost turn is closed")
    after = lab.events(chat)
    assert after[: len(before)] == before
    assert [e["data"]["outcome"] for e in after if e["type"] == "turn.finished"] == ["completed", "interrupted"]
    lab.say(chat, "третье", "now")
    until(lambda: lab.settled(chat), "the chat goes on")
