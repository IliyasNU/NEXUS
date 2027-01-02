"""A local stand-in for the model APIs, so that the real CLIs can be tested without an account.

The "model" follows a script: a list of steps, one per request that offers tools.
  {"tool": name, "input": {...}}   ask the CLI to run a tool
  {"text": "..."}                  finish with a message
  {"error": status, "body": {...}, "headers": {...}}
Also `"wait": threading.Event` in any step: the answer comes only then.
"""

from __future__ import annotations

import contextlib
import itertools
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

numbers = itertools.count(1)


class FakeModels:
    def __init__(self, script: list[dict[str, Any]]) -> None:
        self.script = list(script)
        self.requests: list[tuple[str, dict[str, Any]]] = []
        self.position = 0
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self) -> None:
                raw = self.rfile.read(int(self.headers.get("content-length") or 0))
                try:
                    body = json.loads(raw) if raw else {}
                except ValueError:
                    body = {}
                path = self.path.split("?")[0]
                fake.requests.append((path, body))
                if path.endswith("/messages"):
                    self.answer(fake.next_step(body), anthropic_events, body)
                elif path.endswith("/responses"):
                    self.answer(fake.next_step(body), openai_events, body)
                else:
                    self.reply(200, b"{}", "application/json")

            def do_GET(self) -> None:
                fake.requests.append((self.path, {}))
                self.reply(404, b"{}", "application/json")

            do_HEAD = do_GET

            def answer(self, step: dict[str, Any], render: Any, body: dict[str, Any]) -> None:
                if "wait" in step:
                    step["wait"].wait(30)
                if "error" in step:
                    data = json.dumps(step["body"]).encode()
                    self.reply(step["error"], data, "application/json", step.get("headers", {}))
                    return
                stream = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in render(step, body))
                self.reply(200, stream.encode(), "text/event-stream")

            def reply(self, status: int, data: bytes, kind: str, headers: dict[str, str] | None = None) -> None:
                self.send_response(status)
                for name, value in {"content-type": kind, "content-length": str(len(data)), **(headers or {})}.items():
                    self.send_header(name, value)
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(data)

            def handle(self) -> None:
                with contextlib.suppress(ConnectionError):  # the program was ended in the middle
                    super().handle()

            def log_message(self, *_: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def next_step(self, body: dict[str, Any]) -> dict[str, Any]:
        if not body.get("tools"):
            return {"text": "ok"}  # side requests such as titles
        step = self.script[min(self.position, len(self.script) - 1)]
        self.position += 1
        return step

    def __enter__(self) -> FakeModels:
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_: Any) -> None:
        self.server.shutdown()
        self.server.server_close()


def anthropic_events(step: dict[str, Any], body: dict[str, Any]) -> list[dict[str, Any]]:
    message = {
        "id": f"msg_{next(numbers)}", "type": "message", "role": "assistant", "model": body.get("model", "fake"),
        "content": [],
        "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 100, "output_tokens": 1},
    }  # fmt: skip
    if "tool" in step:
        block = {
            "type": "tool_use",
            "id": f"toolu_{next(numbers)}",
            "name": step["tool"],
            "input": {},
        }
        delta = {"type": "input_json_delta", "partial_json": json.dumps(step["input"])}
        reason = "tool_use"
    else:
        block, delta, reason = {"type": "text", "text": ""}, {"type": "text_delta", "text": step["text"]}, "end_turn"
    return [
        {"type": "message_start", "message": message},
        {"type": "content_block_start", "index": 0, "content_block": block},
        {"type": "content_block_delta", "index": 0, "delta": delta},
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {"stop_reason": reason, "stop_sequence": None},
            "usage": {"output_tokens": 20},
        },
        {"type": "message_stop"},
    ]


def openai_events(step: dict[str, Any], body: dict[str, Any]) -> list[dict[str, Any]]:
    if "tool" in step:
        item = {
            "type": "function_call", "id": f"fc_{next(numbers)}", "call_id": f"call_{next(numbers)}",
            "name": step["tool"], "arguments": json.dumps(step["input"]), "status": "completed",
        }  # fmt: skip
    else:
        text = {"type": "output_text", "text": step["text"], "annotations": []}
        item = {
            "type": "message",
            "id": f"msg_{next(numbers)}",
            "role": "assistant",
            "status": "completed",
            "content": [text],
        }
    usage = {
        "input_tokens": 100, "input_tokens_details": {"cached_tokens": 40}, "output_tokens": 20,
        "output_tokens_details": {"reasoning_tokens": 0}, "total_tokens": 120,
    }  # fmt: skip
    response = {"id": "resp_1", "object": "response", "status": "completed", "output": [item], "usage": usage}
    return [
        {"type": "response.created", "response": {"id": "resp_1", "status": "in_progress"}},
        {"type": "response.output_item.added", "output_index": 0, "item": {**item, "status": "in_progress"}},
        {"type": "response.output_item.done", "output_index": 0, "item": item},
        {"type": "response.completed", "response": response},
    ]
