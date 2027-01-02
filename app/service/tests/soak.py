"""W4 and Б7 over hours: `python tests/soak.py FOLDER_OF_A_BUILD HOURS REPORT.csv`.

Three chats, each with a message every half minute, in the built program with its window. Every minute the memory goes into
the report, and every connection to another computer is remembered. Agents are scripted and not counted.
"""

from __future__ import annotations

import csv
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).parent
sys.path += [str(HERE / name) for name in ("core", "agents", "desktop")]
os.environ["NEXUS2_BUILT"] = sys.argv[1]

from cdp import Page  # noqa: E402
from core_lab import Lab, end_all  # noqa: E402
from scripted_lab import scripted, write  # noqa: E402
from watch import Watch  # noqa: E402

STEPS = ["tool", "echo", "edit", "echo"]


def main(built: Path, hours: float, report: Path) -> int:
    root = Path(os.path.realpath(tempfile.mkdtemp(prefix="nexus2-soak-")))
    lab = Lab(root)
    programs = {
        name: scripted(root, name, steps=STEPS * 20_000, files={f"{name}.txt": "строка\n" * 50})
        for name in ("claude", "codex")
    }
    lab.agents = ["--programs", str(write(root, **programs))]
    assert lab.start()
    chats = [lab.chat(f"Мои проекты/тест {n}", agent) for n, agent in ((1, "claude"), (2, "codex"), (3, "claude"))]
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    window = subprocess.Popen(
        [str(built / "NEXUS2.exe"), "--data", str(lab.data), *lab.agents, "--debug-port", str(port), "--quiet", "1"]
    )
    page = Page(port)
    begin, sent, failures = time.monotonic(), 0, 0
    with Watch(window.pid, lab.data) as watch, report.open("w", newline="", encoding="utf-8") as file:
        table = csv.writer(file)
        table.writerow(["minute", "total", "window", "webview", "service", "hosts", "turns", "foreign"])
        while time.monotonic() - begin < hours * 3600:
            minute = round((time.monotonic() - begin) / 60)
            for _ in range(2):
                for number, chat in enumerate(chats):
                    try:
                        lab.say(chat, f"Сообщение {sent}. " + "Слова в сообщении. " * 20, "queue")
                        sent += 1
                    except Exception as error:
                        failures += 1
                        print("not sent:", error, flush=True)
                    page.run(f"document.querySelectorAll('.chat-nav-item')[{number}]?.click()")
                    time.sleep(8)
            memory = watch.memory()
            columns = [memory.get(name, 0) for name in ("nexus2.exe", "msedgewebview2.exe", "service", "host")]
            table.writerow([minute, round(sum(columns), 1), *columns, sent, len(watch.foreign)])
            file.flush()
        finished = [sum(e["type"] == "turn.finished" for e in lab.events(chat)) for chat in chats]
    print(
        f"sent {sent}, finished {finished}, failures {failures}, connections to others: {sorted(watch.foreign)}",
        flush=True,
    )
    window.kill()
    lab.kill()
    end_all(root)
    return int(bool(failures or watch.foreign or sum(finished) != sent))


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), float(sys.argv[2]), Path(sys.argv[3])))
