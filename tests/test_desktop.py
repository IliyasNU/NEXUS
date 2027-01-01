"""NEXUS Desktop for Windows. Only Windows can compile and run it, so its source is checked for what must be in it."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from nexus import background, db, queries
from nexus.config import Config
from nexus.util import NexusError

DESKTOP = Path(__file__).parent.parent / "desktop"
# Verbatim and plain strings, characters, comments: braces in them do not count.
LITERAL = re.compile(r'@"(?:[^"]|"")*"|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])+\'|//[^\n]*|/\*.*?\*/', re.DOTALL)


@pytest.fixture(scope="module")
def source() -> str:
    return (DESKTOP / "Nexus.cs").read_text(encoding="utf-8")


def body(source: str, signature: str) -> str:
    """A method, from its signature to the brace that closes it."""
    start = source.index(signature)
    code = LITERAL.sub(lambda m: " " * len(m[0]), source)
    depth = 0
    for at in range(code.index("{", start), len(code)):
        depth += {"{": 1, "}": -1}.get(code[at], 0)
        if not depth:
            return source[start : at + 1]
    raise AssertionError(f"{signature} is never closed")


def test_brackets_are_balanced(source):
    expected: list[str] = []
    for sign in re.sub(r"[^(){}\[\]]", "", LITERAL.sub("", source)):
        if sign in "({[":
            expected.append({"(": ")", "{": "}", "[": "]"}[sign])
        else:
            assert expected and expected.pop() == sign
    assert not expected


def test_the_compiler_of_windows_understands_it(source):
    """csc.exe of .NET Framework stops at C# 5."""
    code = LITERAL.sub('""', source)
    for newer in (
        r"\?\.\w",
        r"\$@?\"",
        r"\bnameof\s*\(",
        r"\bout\s+(?:var|string|int|bool|object)\s+\w+\s*\)",
        r"\?\?=",
    ):
        assert not re.search(newer, code), newer
    build = (DESKTOP / "Build.ps1").read_text(encoding="utf-8")
    references = set(re.findall(r"/reference:(?:\$Output\\)?([\w.]+\.dll)", build))
    assert references == {
        "System.dll",
        "System.Drawing.dll",
        "System.Web.Extensions.dll",
        "System.Windows.Forms.dll",
        "Microsoft.Web.WebView2.Core.dll",
        "Microsoft.Web.WebView2.WinForms.dll",
    }
    assert source.count('Version("1.1.0.0")') == 2


def test_it_lives_in_the_tray(source):
    assert "new NotifyIcon()" in source and "new ContextMenuStrip()" in source
    for item in ("Открыть", "Пауза", "Продолжить", "Автозапуск при входе", "Выход"):
        assert f'new ToolStripMenuItem("{item}")' in source
    for text in ("работает", "на паузе", "ждут решений: ", "нет связи"):
        assert f'"{text}"' in body(source, "void Describe()")
    assert "63)" in body(source, "void Describe()")  # Windows refuses a longer text
    window = body(source, "public Window(")
    closing = window[window.index("FormClosing +=") :]
    assert "CloseReason.UserClosing || exiting" in closing
    assert closing.index("e.Cancel = true") < closing.index("Hide()") < closing.index("продолжает работу в трее")
    leaving = body(source, "void Exit()") + body(source, "void Release()")
    for step in ("exiting = true", "tray.Dispose()", "timer.Stop()", "waiting.Unregister(", "Close()"):
        assert step in leaving


def test_a_second_start_brings_the_window_back(source):
    main = body(source, "static void Main(")
    assert '"--minimized"' in main and '"--tray"' in main
    assert main.index(r'@"Local\NexusDesktop.Wake.1"') < main.index("new Mutex(")  # or a signal could be lost
    assert main.index("if (tray) return;") < main.index("wake.Set()")
    assert "RegisterWaitForSingleObject(wake" in source
    opening = body(source, "void OpenWindow(")
    for step in ("Show()", "WindowState = FormWindowState.Normal", "Activate()", "SetForegroundWindow(Handle)"):
        assert step in opening


def test_it_starts_with_windows(source):
    assert r'@"Software\Microsoft\Windows\CurrentVersion\Run"' in source and "Registry.CurrentUser" in source
    assert "Application.ExecutablePath" in body(source, "static string AutostartCommand()")
    assert "--minimized" in body(source, "static string AutostartCommand()")


def test_it_watches_and_tells(source):
    assert 'Call("GET", "state", secret)' in body(source, "async Task Poll()")
    assert 'Call("POST", wanted ? "system/pause" : "system/resume", secret)' in body(source, "async Task SetPaused(")
    assert "tray.ShowBalloonTip(" in source and "BalloonTipClicked += (s,e) => OpenWindow(balloonTarget)" in source
    assert "if (!IsLocal(url)) return;" in body(source, "void FromPage(")
    known = json.loads((Path(background.__file__).parent / "messages.ru.json").read_text(encoding="utf-8"))
    for kind, words in known["approval"].items():
        assert f'case "{kind}": return "{words}";' in source


def test_the_key_stays_in_memory(source):
    call = body(source, "static string Call(")
    assert 'Headers[HttpRequestHeader.Authorization] = "Bearer " + key' in call
    assert 'WebRequest.Create(Home + "api/" + path)' in call
    assert "request.Proxy = null" in call and "AllowAutoRedirect = false" in call
    assert 'const string Origin = "http://localhost:8787";' in source
    code = "\n".join(line.split("//")[0] if "://" not in line else line for line in source.splitlines())
    uses = [line.strip() for line in code.splitlines() if re.search(r"\b(?:key|secret)\b", LITERAL.sub("", line))]
    for line in uses:
        assert not re.search(r"Process|Navigate|Balloon|OpenBrowser|\bText\b|SetValue|File\.|Log|Write", line), line
    assert sum('"Bearer "' in line for line in source.splitlines()) == 2  # its own requests and those of the page


def test_orbit_works_as_before(source):
    assert r'case "\"orbit-integrations\"": OpenBrowser(Home + "integrations/"); break;' in source
    assert r'case "\"orbit\"": OpenBrowser("http://localhost:8000/"); break;' in source
    shortcut = source[source.index("e.KeyCode == Keys.O)") :]
    assert 'OpenBrowser("http://localhost:8000/")' in shortcut[:200]


@pytest.fixture
def windows(monkeypatch) -> list[str]:
    commands: list[str] = []
    monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
    monkeypatch.setattr(background, "_powershell", lambda command: commands.append(command) or True)
    return commands


def home(tmp_path: Path, **settings: int) -> Config:
    (tmp_path / "home").mkdir()
    return Config(home=tmp_path / "home", **settings)  # type: ignore[arg-type]


@pytest.fixture
def ubuntu(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(background.getpass, "getuser", lambda: "tester")
    monkeypatch.setattr(background.subprocess, "check_output", lambda *a, **kw: b"tester")
    root = tmp_path / ".nexus"
    root.mkdir()
    return Config(home=root)


def test_autostart_prefers_the_desktop(windows, ubuntu):
    config = ubuntu
    background.autostart(config, True)
    [command] = windows
    assert r"GetFolderPath('LocalApplicationData') + '\NEXUS\Desktop\NEXUS.exe'" in command
    desktop, alone = command.split("if (Test-Path -LiteralPath $app) { ")[1].split(" } else { ")
    assert "$link.TargetPath = $app" in desktop and "$link.Arguments = '--minimized'" in desktop
    assert "$link.Arguments = '-d Ubuntu -u " in alone and str(config.home / "serve.sh") in alone
    assert "Start-Process -WindowStyle Hidden wsl.exe" in alone and "powershell.exe" in alone
    assert command.endswith("$link.Save()")


@pytest.mark.parametrize(("distribution", "port"), [("Debian", 8787), ("Ubuntu", 9000)])
def test_autostart_does_not_use_a_desktop_that_reaches_another_nexus(
    windows, tmp_path, monkeypatch, distribution, port
):
    monkeypatch.setenv("WSL_DISTRO_NAME", distribution)
    background.autostart(home(tmp_path, port=port), True)
    assert "--minimized" not in windows[0] and f"'-d {distribution} -u " in windows[0]


def test_autostart_off_removes_both_entries(windows, tmp_path):
    background.autostart(home(tmp_path), False)
    [command] = windows
    assert r"'\NEXUS.lnk'" in command and "Remove-Item " in command and "CreateShortcut" not in command
    assert r"CurrentVersion\Run' NEXUS" in command and "Remove-ItemProperty" in command


def test_autostart_says_when_windows_refuses(windows, tmp_path, monkeypatch):
    monkeypatch.setattr(background, "_powershell", lambda command: False)
    with pytest.raises(NexusError, match="Windows did not allow it"):
        background.autostart(home(tmp_path), True)


@pytest.mark.parametrize("case", ["custom", "other", "unknown"])
def test_autostart_keeps_launcher(windows, ubuntu, tmp_path, monkeypatch, case):
    def probe(command, **kwargs):
        assert case != "custom"
        assert command[-2:] == ["id", "-un"] and "-u" not in command
        if case == "unknown":
            raise OSError
        return b"other"

    monkeypatch.setattr(background.subprocess, "check_output", probe)
    config = home(tmp_path) if case == "custom" else ubuntu
    background.autostart(config, True)
    assert "--minimized" not in windows[0]
    assert f"-u tester --exec {config.home / 'serve.sh'}" in windows[0]


def test_tray_tracks_distinct_requests_beyond_first_page(store, source):
    with store.write() as tx:
        for i in range(104):
            tx.insert(
                db.approvals,
                id=str(i),
                subject=str(i),
                kind="accept",
                title="Same",
                state="pending",
                detail={},
                created_at=f"{i:03}",
            )
        state = queries.overview(tx)
        assert len(state["approvals"]) == 100
        assert {row["id"] for row in state["extra_approvals"]} == {"100", "101", "102", "103"}
        tx.update(db.approvals, "0", state="approved")
        state = queries.overview(tx)
        assert {row["id"] for row in state["extra_approvals"]} == {"101", "102", "103"}
    assert 'Field(found, "extra_approvals")' in source
    assert "!pending.Contains(id)" in body(source, "void Announce(")
    assert "if (fromPage && text == balloonText" in body(source, "void Notify(")
