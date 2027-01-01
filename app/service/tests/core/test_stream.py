"""The live stream: resumes without gaps, and nothing comes twice."""

from __future__ import annotations

import json
import sqlite3
import time

from core_lab import Lab, until


def test_a_window_that_comes_late_or_again_misses_nothing(lab: Lab) -> None:
    assert lab.start()
    chat = lab.chat()
    since = lab.call("GET", "/api/state")["service"]["seq"]
    lab.say(chat, "раз [steps=10]")
    seen = []
    for _ in range(6):  # the connection breaks again and again
        with lab.stream(since) as events:
            for event, _ in zip(events, range(4), strict=False):
                if "seq" in event:
                    assert event["seq"] > since
                    since = event["seq"]
                    seen.append(event)
    until(lambda: lab.settled(chat), "the answer")
    last = lab.events(chat)[-1]["seq"]
    with lab.stream(since) as events:
        while since < last:
            if "seq" in (event := next(events)):
                since = event["seq"]
                seen.append(event)
    begun = seen[0]["seq"]
    assert seen == [e for e in lab.events(chat) if e["seq"] >= begun]


def test_the_text_that_is_being_written(lab: Lab) -> None:
    assert lab.start()
    chat = lab.chat()
    lab.say(chat, "медленно [delay=0.7]")
    with lab.stream(0) as events:
        first = next(e for e in events if e["type"] == "text.delta")
    with lab.stream(10**9) as events:
        text = ""
        for event in events:
            if event["type"] == "text.snapshot":
                text = event["data"]["text"]
            elif event["type"] == "text.delta":
                text += event["data"]["text"]
            elif event["type"] == "text.done":
                break
    assert text == event["data"]["text"]
    assert text.startswith(first["data"]["text"])
    assert "seq" not in first


def test_the_text_after_a_crash_of_the_service(lab: Lab) -> None:
    assert lab.start()
    chat = lab.chat()
    lab.say(chat, "медленно [delay=0.7]")
    with lab.stream(0) as events:
        next(e for e in events if e["type"] == "text.delta")
    lab.kill()
    assert lab.start()
    with lab.stream(0) as events:
        text = ""
        for event in events:
            if event["type"] == "text.snapshot":
                text = event["data"]["text"]
            elif event["type"] == "text.delta":
                text += event["data"]["text"]
            elif event["type"] == "text.done":
                break
    assert text == event["data"]["text"] == "Понял: медленно [delay=0.7] 👍 готово."


def test_a_long_chat_opens_fast(lab: Lab) -> None:
    """The part of the service in W3: 5000 messages."""
    assert lab.start()
    chat = lab.chat()
    lab.kill()
    database = sqlite3.connect(lab.data / "nexus2.db")
    database.executemany(
        "INSERT INTO events (chat_id, turn_id, at, type, data) VALUES (?, ?, '2027-01-01T00:00:00.000Z', ?, ?)",
        [
            (chat, f"t{i}", kind, json.dumps({"message_id": f"m{i}", "block_id": f"b{i}", "text": "слово " * 100}))
            for i in range(5000)
            for kind in ("message.added", "message.state", "turn.started", "text.done", "turn.finished")
        ],
    )
    database.commit()
    database.close()
    start = time.perf_counter()
    assert lab.start()
    started = time.perf_counter() - start
    start = time.perf_counter()
    lab.call("GET", "/api/state")
    page = lab.call("GET", f"/api/chats/{chat}/events?limit=100")
    opened = time.perf_counter() - start
    assert len(page["events"]) == 100 and page["has_more"]
    start = time.perf_counter()
    lab.say(chat, "ещё")
    sent = time.perf_counter() - start
    print(f"start {started:.2f} s, open {opened * 1000:.0f} ms, send {sent * 1000:.0f} ms")
    assert opened < 0.5 and sent < 0.2
