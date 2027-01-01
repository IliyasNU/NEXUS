"""Live events for the windows, and the text that is being written right now (it is not in the journal)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field

from .store import Event, Store
from .util import now

BACKLOG = 5000
"""A window that is this far behind is disconnected. It comes back and reads the journal instead of our memory."""
HEARTBEAT = 15.0


@dataclass
class Block:
    turn_id: str | None
    first_n: int
    parts: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        if len(self.parts) > 1:
            self.parts = ["".join(self.parts)]
        return self.parts[0] if self.parts else ""


class Hub:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.blocks: dict[str, dict[str, Block]] = {}
        self.queues: set[asyncio.Queue[Event | None]] = set()
        store.listeners.append(self.publish)

    def publish(self, events: Sequence[Event]) -> None:
        for queue in list(self.queues):
            for event in events:
                if queue.qsize() >= BACKLOG:
                    self.queues.discard(queue)
                    while not queue.empty():
                        queue.get_nowait()
                    queue.put_nowait(None)
                    break
                queue.put_nowait(event)

    def delta(self, chat_id: str, turn_id: str | None, block_id: str, text: str, n: int, quiet: bool) -> None:
        block = self.blocks.setdefault(chat_id, {}).setdefault(block_id, Block(turn_id, n))
        block.parts.append(text)
        if not quiet:
            self.publish([_live("text.delta", chat_id, turn_id, block_id, text)])

    def snapshot(self, chat_id: str) -> None:
        """After the text was built again from what the host had kept."""
        blocks = self.blocks.get(chat_id, {})
        self.publish([_live("text.snapshot", chat_id, b.turn_id, block_id, b.text) for block_id, b in blocks.items()])

    def end_block(self, chat_id: str, block_id: str) -> None:
        self.blocks.get(chat_id, {}).pop(block_id, None)

    def take_blocks(self, chat_id: str) -> dict[str, Block]:
        return self.blocks.pop(chat_id, {})

    async def follow(self, after: int) -> AsyncIterator[bytes]:
        """First the journal, then what is being written, then live. Nothing is missing or doubled in between."""
        queue: asyncio.Queue[Event | None] = asyncio.Queue()
        self.queues.add(queue)
        # No await between these lines: the queue begins exactly where `upto` and the snapshots end.
        upto = self.store.last_seq()
        open_blocks = [
            _live("text.snapshot", chat_id, block.turn_id, block_id, block.text)
            for chat_id, blocks in self.blocks.items()
            for block_id, block in blocks.items()
        ]
        try:
            yield b": nexus\n\n"
            while after < upto and (events := self.store.events_after(after, 500)):
                events = [event for event in events if event["seq"] <= upto]
                if not events:
                    break
                after = events[-1]["seq"]
                yield b"".join(map(_sse, events))
            if open_blocks:
                yield b"".join(map(_sse, open_blocks))
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), HEARTBEAT)
                except TimeoutError:
                    yield b": still here\n\n"
                    continue
                if event is None:
                    return
                yield _sse(event)
        finally:
            self.queues.discard(queue)

    def close(self) -> None:
        for queue in self.queues:
            queue.put_nowait(None)


def _live(type: str, chat_id: str, turn_id: str | None, block_id: str, text: str) -> Event:
    return {"chat_id": chat_id, "turn_id": turn_id, "at": now(), "type": type,
            "data": {"block_id": block_id, "text": text}}  # fmt: skip


def _sse(event: Event) -> bytes:
    head = f"id: {event['seq']}\n" if "seq" in event else ""
    return f"{head}data: {json.dumps(event, ensure_ascii=False)}\n\n".encode()
