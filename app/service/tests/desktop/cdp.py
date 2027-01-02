"""Just enough of the Chrome DevTools Protocol to use a page like a person does. No package needed."""

from __future__ import annotations

import base64
import json
import os
import socket
import struct
import time
import urllib.request
from typing import Any
from urllib.parse import urlsplit


class Page:
    def __init__(self, port: int, seconds: float = 40) -> None:
        end = time.monotonic() + seconds
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        while True:
            try:
                targets = json.load(opener.open(f"http://127.0.0.1:{port}/json", timeout=2))
                if pages := [t for t in targets if t["type"] == "page" and t["url"].startswith("http://127.0.0.1")]:
                    break
            except OSError:
                pass
            assert time.monotonic() < end, "the window shows no page"
            time.sleep(0.2)
        url = urlsplit(pages[0]["webSocketDebuggerUrl"])
        self.socket = socket.create_connection((url.hostname, url.port), timeout=30)
        key = base64.b64encode(os.urandom(16)).decode()
        self.socket.sendall(
            f"GET {url.path} HTTP/1.1\r\nHost: {url.netloc}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode()
        )
        self.stream = self.socket.makefile("rb")
        while self.stream.readline() != b"\r\n":
            pass
        self.number = 0

    def call(self, method: str, **params: Any) -> Any:
        self.number += 1
        data = json.dumps({"id": self.number, "method": method, "params": params}).encode()
        mask = os.urandom(4)
        size = bytes([0x80 | len(data)]) if len(data) < 126 else b"\xfe" + struct.pack(">H", len(data))
        self.socket.sendall(b"\x81" + size + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))
        while True:
            answer = json.loads(self._frame())
            if answer.get("id") == self.number:
                assert "error" not in answer, answer
                return answer["result"]

    def _frame(self) -> bytes:
        content = b""
        while True:
            first, second = self.stream.read(2)
            size = second & 0x7F
            if size == 126:
                [size] = struct.unpack(">H", self.stream.read(2))
            elif size == 127:
                [size] = struct.unpack(">Q", self.stream.read(8))
            content += self.stream.read(size)
            if first & 0x80:
                return content

    def run(self, script: str) -> Any:
        result = self.call("Runtime.evaluate", expression=script, returnByValue=True, awaitPromise=True)
        assert "exceptionDetails" not in result, result
        return result["result"].get("value")

    def text(self) -> str:
        return str(self.run("document.body.innerText"))

    def until(self, script: str, seconds: float = 20) -> Any:
        end = time.monotonic() + seconds
        while not (found := self.run(script)):
            assert time.monotonic() < end, f"{script} stays false. The page says:\n{self.text()[:3000]}"
            time.sleep(0.05)
        return found

    def sees(self, text: str, seconds: float = 20) -> None:
        self.until(f"document.body.innerText.includes({json.dumps(text)})", seconds)

    def click(self, label: str) -> None:
        self.click_in("body", label)

    def click_in(self, where: str, label: str) -> None:
        """A real click with the mouse on the button with this name."""
        find = f"[...document.querySelectorAll('{where} button')].find(b => b.innerText.trim() === {json.dumps(label)} && !b.disabled)"
        self.until(f"!!{find}")
        box = self.run(f"(() => {{ const b = {find}; b.scrollIntoView({{block: 'nearest'}}); const r = b.getBoundingClientRect();"
                       " return [r.x + r.width / 2, r.y + r.height / 2]; })()")  # fmt: skip
        for kind in ("mousePressed", "mouseReleased"):
            self.call("Input.dispatchMouseEvent", type=kind, x=box[0], y=box[1], button="left", clickCount=1)

    def say(self, text: str) -> None:
        self.until("!!document.querySelector('.composer-textarea')")
        for _ in range(20):  # a window that has just opened takes no keys yet
            self.run("document.querySelector('.composer-textarea').focus()")
            self.call("Input.insertText", text=text)
            if self.run("document.querySelector('.composer-textarea').value"):
                break
            time.sleep(0.1)
        for kind in ("keyDown", "keyUp"):
            self.call("Input.dispatchKeyEvent", type=kind, key="Enter", code="Enter", windowsVirtualKeyCode=13)

    def picture(self, path: str) -> None:
        with open(path, "wb") as file:
            file.write(base64.b64decode(self.call("Page.captureScreenshot")["data"]))
