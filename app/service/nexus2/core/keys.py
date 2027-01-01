"""One service per user, and how a new window gets the keys of the one that runs.

The named pipe is both: only the first process can create it, so it is the lock, and it ends with its process. Only this
user can open it. Agents are this user as well, so whoever asks is looked at first (jobs.py).
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

import pywintypes
import win32api
import win32con
import win32file
import win32pipe
import win32process
import win32security
import winerror

from .jobs import belongs_to_agent
from .paths import key as path_key
from .util import AppError

log = logging.getLogger("nexus2")
FIRST_INSTANCE = 0x00080000
REJECT_REMOTE = 0x00000008
WAIT = 20.0


def pipe_name(data: Path) -> str:
    return rf"\\.\pipe\NEXUS2-{hashlib.sha256(path_key(data).encode()).hexdigest()[:32]}"


class KeyPipe:
    """Hands out the line for the window. Created before anything else is touched."""

    def __init__(self, handle: Any) -> None:
        self.handle = handle
        self.ready = threading.Event()
        self.line = b""
        threading.Thread(target=self._serve, daemon=True, name="keys").start()

    @classmethod
    def claim(cls, data: Path) -> KeyPipe | None:
        """None if another service is there already."""
        token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
        user = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
        sddl = f"D:P(A;;GA;;;{win32security.ConvertSidToStringSid(user)})"
        attributes = win32security.SECURITY_ATTRIBUTES()
        attributes.SECURITY_DESCRIPTOR = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
            sddl, win32security.SDDL_REVISION_1
        )
        try:
            handle = win32pipe.CreateNamedPipe(
                pipe_name(data), win32pipe.PIPE_ACCESS_DUPLEX | FIRST_INSTANCE,
                win32pipe.PIPE_TYPE_BYTE | REJECT_REMOTE, 1, 4096, 4096, 0, attributes,
            )  # fmt: skip
        except pywintypes.error as error:
            if error.winerror in (winerror.ERROR_ACCESS_DENIED, winerror.ERROR_PIPE_BUSY):
                return None
            raise
        return cls(handle)

    def open(self, line: bytes) -> None:
        self.line = line
        self.ready.set()

    def _serve(self) -> None:
        while True:
            try:
                try:
                    win32pipe.ConnectNamedPipe(self.handle, None)
                except pywintypes.error as error:
                    if error.winerror != winerror.ERROR_PIPE_CONNECTED:
                        raise
                self.ready.wait()
                win32file.WriteFile(self.handle, self._answer())
                self._until_read()
            except pywintypes.error as error:
                if error.winerror not in (winerror.ERROR_NO_DATA, winerror.ERROR_BROKEN_PIPE):
                    log.warning("the pipe for the keys: %s", error.strerror)
                    time.sleep(0.1)
            finally:
                win32pipe.DisconnectNamedPipe(self.handle)

    def _answer(self) -> bytes:
        try:
            refused = belongs_to_agent(win32pipe.GetNamedPipeClientProcessId(self.handle))
        except Exception:
            log.exception("it could not be found out who asks for the keys")
            refused = True
        if refused:
            log.warning("refused to hand out the keys")
            return json.dumps(AGENT_ASKS.body(), ensure_ascii=False).encode() + b"\n"
        return self.line

    def _until_read(self) -> None:
        """Disconnecting throws away what was not read yet. Who never reads cannot hold up the others for long."""
        end = time.monotonic() + 2
        while time.monotonic() < end:
            win32pipe.PeekNamedPipe(self.handle, 0)  # fails as soon as the other side has closed
            time.sleep(0.01)


AGENT_ASKS = AppError(403, "agent_asks", "Агент не может получить ключи NEXUS.")


def ask(data: Path) -> bytes | None:
    """The line of the running service. None if it has gone meanwhile."""
    end = time.monotonic() + WAIT
    while True:
        try:
            handle: Any = win32file.CreateFile(
                pipe_name(data),
                win32con.GENERIC_READ | win32con.GENERIC_WRITE,
                0,
                None,
                win32con.OPEN_EXISTING,
                0,
                None,
            )
            break
        except pywintypes.error as error:
            if error.winerror == winerror.ERROR_FILE_NOT_FOUND:
                return None
            if error.winerror != winerror.ERROR_PIPE_BUSY or time.monotonic() > end:
                raise
            time.sleep(0.05)
    try:
        # Somebody else could have taken the name while no service was running.
        if _program(win32pipe.GetNamedPipeServerProcessId(handle)) != _program(win32api.GetCurrentProcessId()):
            raise AppError(403, "foreign_service", "Вместо службы NEXUS отвечает другая программа.")
        line = b""
        while not line.endswith(b"\n"):
            line += win32file.ReadFile(handle, 4096)[1]
        return line
    except pywintypes.error:
        return None
    finally:
        win32file.CloseHandle(handle)


def _program(pid: int) -> str:
    process = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    return str(win32process.GetModuleFileNameEx(process, 0)).lower()
