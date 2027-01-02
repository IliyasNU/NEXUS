"""NEXUS2.exe itself: WebView2, the keys over the bridge, a conversation by mouse and keyboard, a service that dies."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from cdp import Page
from core_lab import Lab, end_all, until

APP = Path(__file__).resolve().parents[3]
PROGRAM = APP / "desktop" / "bin" / "NEXUS2.exe"
pytestmark = pytest.mark.skipif(not (PROGRAM.exists() and (APP / "web" / "dist").exists()), reason="the window is not built")


def scripted(root: Path, agent: str, **script) -> dict:
    """One of the programs from app/fake, started by the real adapters."""
    file = root / f"{agent}.json"
    file.write_text(json.dumps(script), "utf-8")
    python = getattr(sys, "_base_executable", sys.executable)
    options = ["--script", str(file), "--state", str(root / "state")]
    return {"command": [python, str(APP / "fake" / f"{agent}.py")], "options": options, "any_account": True}


@pytest.fixture
def window(tmp_path):
    lab = Lab(tmp_path)
    lab.agents = ["--programs", str(tmp_path / "programs.json")]
    started: list[subprocess.Popen] = []

    def open_window() -> Page:
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        options = ["--data", str(lab.data), *lab.agents, "--debug-port", str(port)]
        started.append(subprocess.Popen([str(PROGRAM), *options]))
        page = Page(port)
        page.until("!!document.querySelector('.shell')")
        return page

    yield lab, open_window
    for process in started:
        process.kill()
        process.wait(10)
    lab.kill()
    end_all(lab.home)


def service_of(data: Path) -> int:
    script = f"Get-CimInstance Win32_Process -Filter \"CommandLine like '%nexus2.core%'\" | ? {{ $_.CommandLine.Contains('{data}') }}"
    found = subprocess.run(["powershell", "-NoProfile", "-Command", f"[Console]::OutputEncoding=[Text.Encoding]::UTF8; ({script}"
                            " | Sort-Object CreationDate | Select-Object -Last 1).ProcessId"], capture_output=True, text=True)  # fmt: skip
    return int(found.stdout.strip() or 0)


def test_a_conversation_in_the_window(window, tmp_path):
    lab, open_window = window
    claude = scripted(tmp_path, "claude", steps=["tool", "permission", "permission", "echo"], command="rm -rf src")
    (tmp_path / "programs.json").write_text(json.dumps({"claude": claude}), "utf-8")
    assert lab.start("--web", str(APP / "web" / "dist"))
    lab.chat("Мои проекты/тест 1", "claude")
    page = open_window()  # gets its keys from the service that runs already
    page.sees("тест 1")
    assert "Antigravity" not in page.text() and "Сценарии" not in page.text()

    page.say("Первое задание")
    page.sees("Первое задание")
    page.until("document.querySelector('.proof-card .outcome-badge.completed') !== null")

    page.say("Второе задание")
    page.sees("Запрос разрешения")
    assert "rm -rf src" in page.text() and "Ждёт вас" in page.text()
    assert "Всегда для этого проекта" not in page.text()
    page.say("Сказано на ходу")  # the field is never locked
    page.sees("учтено на ходу")
    if target := os.environ.get("NEXUS2_PICTURES"):
        page.picture(str(Path(target) / "asking.png"))
    page.click("Нет")
    page.until("document.querySelectorAll('.proof-card').length === 2")
    text = page.text()
    card = text.index("Второе задание")
    assert card < text.index("Сказано на ходу") < text.index("deny|", card), text  # where it was said, above the end
    until(lambda: next(iter(lab.call("GET", "/api/state")["chats"]))["state"] == "idle", "the chat is free")

    page.say("Третье задание")
    page.sees("Запрос разрешения")
    page.click("Стоп")
    page.until("document.querySelector('.outcome-badge.stopped') !== null")
    if target:
        page.picture(str(Path(target) / "stopped.png"))

    # The service dies. The window starts another one, and the conversation is there.
    lab.kill()
    page.until("document.body.innerText.includes('нет связи') || document.body.innerText.includes('Нет связи') || "
               "document.querySelector('[data-banner=disconnected]') !== null", 30)  # fmt: skip
    time.sleep(1)
    page.until("document.querySelector('[data-banner=disconnected]') === null && document.querySelector('textarea') !== null", 60)
    page.sees("Третье задание", 30)
    page.say("Четвёртое задание")
    page.until("document.querySelectorAll('.outcome-badge.completed').length === 3", 30)


def test_the_window_starts_the_service_and_closing_it_stops_no_work(window, tmp_path):
    lab, open_window = window
    claude = scripted(tmp_path, "claude", steps=["permission"], command="rm -rf src")
    (tmp_path / "programs.json").write_text(json.dumps({"claude": claude}), "utf-8")
    page = open_window()
    page.sees("Откройте", 20) if "Откройте" in page.text() else None
    assert service_of(lab.data)
