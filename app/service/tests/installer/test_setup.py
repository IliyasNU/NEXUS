"""The installer on a clean computer: W1, С2 and С3 over an update, and nothing of the user is lost.

Runs only in CI, because it really installs and removes NEXUS for the current user.
"""

from __future__ import annotations

import json
import os
import subprocess
import urllib.request
from pathlib import Path

import pytest
from core_lab import Lab, end_all, until
from scripted_lab import scripted, write

SETUPS = [Path(p) for p in os.environ.get("NEXUS2_SETUPS", "").split(";") if p]
pytestmark = pytest.mark.skipif(
    len(SETUPS) != 2 or not os.environ.get("CI"), reason="only on a computer that nobody uses"
)

LOCAL = Path(os.environ.get("LOCALAPPDATA", ""))
PLACE = LOCAL / "Programs" / "NEXUS2"
DATA = LOCAL / "NEXUS2"
MENU = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs"


def run_setup(setup: Path) -> None:
    subprocess.run(
        [str(setup), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CURRENTUSER", f"/LOG={setup}.log"],
        check=True,
        timeout=300,
    )


def folder(number: int) -> Path:
    [found] = PLACE.glob(f"2.*-{number}")
    return found


@pytest.mark.timeout(600)
def test_install_update_and_remove(tmp_path, monkeypatch):
    other = MENU / "NEXUS.lnk"  # NEXUS 1 has an icon of this name
    other.write_bytes(b"not ours")
    run_setup(SETUPS[0])
    first = folder(1)
    assert (
        (first / "NEXUS2.exe").exists() and (MENU / "NEXUS (новый).lnk").exists() and other.read_bytes() == b"not ours"
    )

    lab = Lab(tmp_path)
    lab.data = DATA  # the everyday place
    lab.agents = ["--programs", str(write(tmp_path, claude=scripted(tmp_path, "claude", steps=["hang"])))]
    monkeypatch.setenv("NEXUS2_BUILT", str(first))
    assert lab.start()
    chat = lab.chat("Мои проекты/тест 1", "claude")
    lab.say(chat, "Долгая работа во время обновления")
    until(lambda: lab.state(chat)["state"] == "working", "the agent works")
    with urllib.request.urlopen(f"http://127.0.0.1:{lab.hello['port']}/") as page:
        assert b"<title>NEXUS</title>" in page.read()

    run_setup(SETUPS[1])  # the service is ended by it, the agent is not
    lab.kill()
    second = folder(2)
    assert (first / "nexus2-host.exe").exists() and (second / "NEXUS2.exe").exists()
    monkeypatch.setenv("NEXUS2_BUILT", str(second))
    assert lab.start()
    assert lab.state(chat)["state"] == "working"
    lab.call("POST", f"/api/chats/{chat}/stop")
    kinds = [e["type"] for e in lab.events(chat)]
    assert kinds.count("turn.started") == kinds.count("turn.finished") == 1

    other.unlink()
    lab.kill()
    end_all(DATA)
    run_setup(SETUPS[1])  # NEXUS 1 has gone: the plain name is free, and the old build too
    assert other.exists() and not (MENU / "NEXUS (новый).lnk").exists() and not first.exists()

    subprocess.run(
        [str(PLACE / "unins000.exe"), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], check=True, timeout=120
    )
    until(lambda: not PLACE.exists(), "the program is gone", 60)
    assert not other.exists() and (DATA / "nexus2.db").exists()
    monkeypatch.delenv("NEXUS2_BUILT")
    assert lab.start()
    assert [m["text"] for m in lab.messages(chat).values()] == ["Долгая работа во время обновления"]
    assert json.loads((tmp_path / "programs.json").read_text("utf-8"))
