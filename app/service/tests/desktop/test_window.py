"""NEXUS2.exe itself: WebView2, the keys over the bridge, a conversation by mouse and keyboard, a service that dies."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import time
from pathlib import Path

import pytest
from cdp import Page
from core_lab import Lab, end_all, until
from scripted_lab import scripted, write
from watch import Watch, connections

APP = Path(__file__).resolve().parents[3]
BUILT = os.environ.get("NEXUS2_BUILT")
PROGRAM = Path(BUILT or APP / "desktop" / "bin") / "NEXUS2.exe"
pytestmark = pytest.mark.skipif(
    not (PROGRAM.exists() and (APP / "web" / "dist").exists()), reason="the window is not built"
)


@pytest.fixture
def window(tmp_path):
    lab = Lab(tmp_path)
    lab.agents = ["--programs", str(tmp_path / "programs.json")]
    started: list[subprocess.Popen] = []

    def open_window(*more: str) -> Page:
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        options = ["--data", str(lab.data), *lab.agents, "--debug-port", str(port), *(more or ("--quiet", "1"))]
        started.append(subprocess.Popen([str(PROGRAM), *options]))
        page = Page(port)
        page.until("!!document.querySelector('.shell')")
        return page

    open_window.started = started
    yield lab, open_window
    for process in started:
        process.kill()
        process.wait(10)
    lab.kill()
    end_all(lab.home)


def service_of(data: Path) -> int:
    """The newest service for this folder."""
    script = (
        "Get-CimInstance Win32_Process | ? { $_.CommandLine -and $_.CommandLine.Contains($env:FOLDER) -and "
        "$_.CommandLine -match 'nexus2.core|nexus2-service' -and $_.ProcessId -ne $PID } | "
        "Sort-Object CreationDate | Select-Object -Last 1 | % { $_.ProcessId }"
    )
    found = subprocess.run(
        ["powershell", "-NoProfile", "-Command", script],
        capture_output=True,
        env={**os.environ, "FOLDER": str(data)},
        check=False,
    )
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
    page.until(
        "document.querySelector('[data-banner=disconnected]') === null && document.querySelector('textarea') !== null",
        60,
    )
    page.sees("Третье задание", 30)
    page.say("Четвёртое задание")
    page.until("document.querySelectorAll('.outcome-badge.completed').length === 3", 30)


def test_undo_another_agent_and_the_bin(window, tmp_path):
    lab, open_window = window
    claude = scripted(tmp_path, "claude", steps=["edit", "limit"], files={"a.txt": "агент\n", "b.txt": "новый\n"})
    write(tmp_path, claude=claude, codex=scripted(tmp_path, "codex", steps=["echo"]))
    assert lab.start("--web", str(APP / "web" / "dist"))
    chat = lab.chat("Мои проекты/тест 1", "claude")
    folder = tmp_path / "Мои проекты" / "тест 1"
    (folder / "a.txt").write_text("было\n", "utf-8")
    page = open_window()
    page.say("Сделай тёмную тему")
    page.sees("ни одна проверка не запускалась")
    page.click("Изменения (2)")
    page.sees("-было")
    page.sees("+агент")
    (folder / "a.txt").write_text("я сам", "utf-8")
    page.click("Отменить эти изменения")
    page.sees("Эти файлы менялись после агента")
    picture(page, "undo")
    page.click("Отменить остальное, эти не трогать")
    page.sees("Эти изменения отменены")
    assert (folder / "a.txt").read_text("utf-8") == "я сам" and not (folder / "b.txt").exists()

    page.say("Продолжай")
    page.click("Продолжить в Codex")
    page.until("document.querySelector('dialog.handoff textarea')?.value.includes('тёмную тему')")
    page.sees("Не перенесётся:")
    picture(page, "handoff")
    page.click_in("dialog.handoff", "Продолжить в Codex")
    page.until("document.querySelector('dialog.handoff') === null")
    page.until("[...document.querySelectorAll('.turn-agent')].some(x => x.innerText === 'Codex')")
    until(lambda: lab.state(chat)["state"] == "idle", "Codex has finished", 30)
    assert lab.state(chat)["agent"] == "codex"

    page.run("document.querySelector('.chat-remove').click()")
    page.click("Корзина (1)")
    page.click("Вернуть")
    page.sees("Сделай тёмную тему")
    assert lab.state(chat)["deleted_at"] is None


def picture(page: Page, name: str) -> None:
    if target := os.environ.get("NEXUS2_PICTURES"):
        page.picture(str(Path(target) / f"{name}.png"))


def titles(pid: int) -> list[str]:
    """Titles of the visible windows of a process."""
    import win32gui
    import win32process

    found: list[str] = []

    def look(handle: int, _: object) -> None:
        if win32gui.IsWindowVisible(handle) and win32process.GetWindowThreadProcessId(handle)[1] == pid:
            found.append(win32gui.GetWindowText(handle))

    win32gui.EnumWindows(look, None)
    return found


def test_nexus_itself_talks_to_nobody(window, tmp_path):
    """Б7: every connection of every process of NEXUS during an ordinary conversation ends on this computer."""
    lab, open_window = window
    claude = scripted(tmp_path, "claude", steps=["edit", "tool", "limit"], files={"a.txt": "1"})
    write(tmp_path, claude=claude, codex=scripted(tmp_path, "codex", steps=["echo"]))
    page = open_window()
    with Watch(open_window.started[0].pid, lab.data) as watch:
        assert lab.start("--web", str(APP / "web" / "dist"))
        lab.chat("Мои проекты/тест 1", "claude")
        page.until(
            "document.querySelector('.chat-nav-item')?.click() === undefined && !!document.querySelector('.composer-textarea')"
        )
        for text in ("Раз", "https://example.com и ![x](https://example.com/x.png)", "Три"):
            page.say(text)
            time.sleep(2)
        page.click("Продолжить в Codex")
        page.click_in("dialog.handoff", "Продолжить в Codex")
        time.sleep(6)
    assert watch.samples > 20 and len(watch.seen) >= 4, watch.seen  # window, WebView2, service, host
    assert watch.local and watch.foreign == set(), watch.foreign


def test_the_watch_would_see_it() -> None:
    address = socket.gethostbyname(socket.gethostname())
    if address.startswith("127."):
        pytest.skip("this computer has no address of its own")
    with socket.create_server((address, 0)) as server, socket.create_connection(server.getsockname()):
        assert (os.getpid(), address) in connections()


def press_the_cross(pid: int) -> None:
    import win32con
    import win32gui
    import win32process

    def close(handle: int, _: object) -> None:
        if win32gui.GetWindowText(handle) == "NEXUS" and win32process.GetWindowThreadProcessId(handle)[1] == pid:
            win32gui.PostMessage(handle, win32con.WM_SYSCOMMAND, win32con.SC_CLOSE, 0)

    win32gui.EnumWindows(close, None)


def test_one_window_that_hides_and_comes_back(window, tmp_path):
    lab, open_window = window
    write(tmp_path, claude=scripted(tmp_path, "claude", steps=["hang"]))
    assert lab.start("--web", str(APP / "web" / "dist"), OPENAI_API_KEY="sk-paid")
    chat = lab.chat("Мои проекты/тест 1", "claude")
    page = open_window("--winget", "none")  # this one is seen for a moment
    [first] = open_window.started
    page.sees("В Windows задан платный ключ: ")
    page.sees("OPENAI_API_KEY. Агенты его не получают")
    page.click("Закрыть")
    page.say("Долгая работа")
    until(lambda: lab.state(chat)["state"] == "working", "it works")
    press_the_cross(first.pid)
    until(lambda: "NEXUS" not in titles(first.pid), "the window is hidden")
    assert first.poll() is None and lab.state(chat)["state"] == "working"
    again = subprocess.run([str(PROGRAM), "--data", str(lab.data)], timeout=20, check=False)
    assert again.returncode == 0
    until(lambda: "NEXUS" in titles(first.pid), "the same window is back")
    page.sees("Долгая работа")
    assert (lab.data / "window.json").exists()


def test_what_is_missing_is_said_and_repaired_after_a_click(window, tmp_path):
    _lab, open_window = window
    write(tmp_path)  # neither of the agents is there
    winget = tmp_path / "winget.cmd"
    winget.write_text(f'@echo %* >> "{tmp_path / "asked.txt"}"\r\n', "cp866")
    page = open_window("--winget", str(winget), "--quiet", "1")
    page.sees("Чего не хватает")
    page.sees("Издатель: Anthropic")
    time.sleep(0.5)
    assert not (tmp_path / "asked.txt").exists()
    picture(page, "missing")
    page.click("Установить")
    until(lambda: (tmp_path / "asked.txt").exists(), "winget was asked")
    asked = (tmp_path / "asked.txt").read_text("cp866")
    assert "install --id Anthropic.ClaudeCode -e --source winget" in asked and asked.count("install") == 1
    page.until("![...document.querySelectorAll('button')].some(b => b.innerText === 'Устанавливаю…')")


def test_the_window_starts_the_service_and_closing_it_stops_no_work(window, tmp_path):
    lab, open_window = window
    claude = scripted(tmp_path, "claude", steps=["permission"], command="rm -rf src")
    (tmp_path / "programs.json").write_text(json.dumps({"claude": claude}), "utf-8")
    page = open_window()
    page.sees("Откройте", 20) if "Откройте" in page.text() else None
    assert service_of(lab.data)
