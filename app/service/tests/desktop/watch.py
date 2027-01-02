"""Looks over the shoulder of NEXUS: who talks to whom, and how much memory it takes. Agents are not counted."""

from __future__ import annotations

import ctypes
import json
import os
import socket
import struct
import subprocess
import threading
import time
from pathlib import Path

from nexus2.core.jobs import _parents

OURS = {"nexus2.exe", "msedgewebview2.exe", "nexus2-service.exe", "nexus2-host.exe", "python.exe"}
_iphlpapi = ctypes.WinDLL("iphlpapi")


def connections() -> list[tuple[int, str]]:
    """Process and the other end of every TCP connection, v4 and v6."""
    found = []
    for family, size, width in ((socket.AF_INET, 24, 4), (socket.AF_INET6, 56, 16)):
        length = ctypes.c_ulong(0)
        _iphlpapi.GetExtendedTcpTable(None, ctypes.byref(length), False, int(family), 5, 0)
        buffer = ctypes.create_string_buffer(length.value + 4096)
        length.value = len(buffer)
        if _iphlpapi.GetExtendedTcpTable(buffer, ctypes.byref(length), False, int(family), 5, 0):
            continue
        [count] = struct.unpack_from("<I", buffer.raw, 0)
        for i in range(count):
            row = buffer.raw[4 + i * size : 4 + (i + 1) * size]
            if width == 4:
                _, _, _, remote, _, pid = struct.unpack("<6I", row)
                address = struct.pack("<I", remote)
            else:
                address, pid = row[24:40], struct.unpack_from("<I", row, 52)[0]
            if any(address):  # not one that only listens
                found.append((pid, socket.inet_ntop(family, address)))
    return found


class Watch:
    def __init__(self, window: int, data: Path) -> None:
        self.window = window
        self.data = str(data)
        self.family: dict[int, str] = {}
        self.seen: set[str] = set()
        self.foreign: set[tuple[str, str]] = set()
        self.local = 0
        self.samples = 0
        self.ended = threading.Event()
        self.threads = [
            threading.Thread(target=self._families, daemon=True),
            threading.Thread(target=self._talks, daemon=True),
        ]

    def __enter__(self) -> Watch:
        for thread in self.threads:
            thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.ended.set()
        for thread in self.threads:
            thread.join(20)

    def memory(self) -> dict[str, float]:
        """Private working set in MB, as the task manager shows it."""
        ids = set(self.family)
        script = "Get-CimInstance Win32_PerfFormattedData_PerfProc_Process | select IDProcess, WorkingSetPrivate | ConvertTo-Json -Compress"
        rows = json.loads(subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, check=True,
                                         creationflags=subprocess.CREATE_NO_WINDOW).stdout)  # fmt: skip
        found: dict[str, float] = {}
        for row in rows:
            if row["IDProcess"] in ids:
                name = self.family[row["IDProcess"]]
                found[name] = round(found.get(name, 0) + int(row["WorkingSetPrivate"]) / 1e6, 1)
        return found

    def _families(self) -> None:
        script = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-CimInstance Win32_Process | "
                  "select ProcessId, Name, CommandLine | ConvertTo-Json -Compress")  # fmt: skip
        while not self.ended.is_set():
            listed = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, check=False,
                                    creationflags=subprocess.CREATE_NO_WINDOW).stdout  # fmt: skip
            try:
                rows = json.loads(listed.decode("utf-8", "replace"))
            except ValueError:
                continue
            parents, family = _parents(), {}
            for row in rows:
                pid, name, line = row["ProcessId"], row["Name"].lower(), row["CommandLine"] or ""
                if name not in OURS or pid == os.getpid():
                    continue
                if pid == self.window or (name == "msedgewebview2.exe" and self._below(pid, parents)):
                    family[pid] = name
                elif self.data in line and ("nexus2.core" in line or "nexus2-service" in line):
                    family[pid] = "service"
                elif self.data in line and ("nexus2.host" in line or "nexus2-host" in line):
                    family[pid] = "host"
            self.family = family
            self.seen |= set(family.values())
            self.ended.wait(1)

    def _below(self, pid: int, parents: dict[int, int]) -> bool:
        for _ in range(6):
            pid = parents.get(pid, 0)
            if pid == self.window:
                return True
        return False

    def _talks(self) -> None:
        while not self.ended.is_set():
            self.samples += 1
            for pid, address in connections():
                if name := self.family.get(pid):
                    if address.startswith("127.") or address == "::1":
                        self.local += 1
                    else:
                        self.foreign.add((name, address))
            time.sleep(0.05)
