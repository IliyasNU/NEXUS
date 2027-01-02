"""`log.jsonl` in the directory of a run: everything a service needs to know after it was away.

A record is written before anybody acts on it. Kinds: an event (`n`, `at`, `type`, `data`, `turn_id`), `taken` (a
message that is about to be passed on, with `how`), `refused` (it was not passed on after all), `answer` and `end`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

FILE = "log.jsonl"
Record = dict[str, Any]


class Writer:
    def __init__(self, run_dir: Path) -> None:
        self.file = (run_dir / FILE).open("ab", buffering=0)

    def write(self, record: Record) -> None:
        self.file.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode() + b"\n")


class Reader:
    """Reads on from where it stopped. A line without its end is not there yet."""

    def __init__(self, run_dir: Path) -> None:
        self.path = run_dir / FILE
        self.position = 0

    def read(self, most: int = 4_000_000) -> list[Record]:
        try:
            with self.path.open("rb") as file:
                file.seek(self.position)
                content = file.read(most)
                while b"\n" not in content and (more := file.read(most)):
                    content += more
        except FileNotFoundError:
            return []
        content = content[: content.rfind(b"\n") + 1]
        self.position += len(content)
        return [json.loads(line) for line in content.splitlines()]
