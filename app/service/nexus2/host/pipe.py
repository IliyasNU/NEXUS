"""The named pipe between a service and a host: one JSON object per line, in both directions.

Only this user can open it. An agent is this user as well, so the host looks at who has connected, and hangs up on
processes of agents: otherwise an agent could answer its own request for permission.
"""

from __future__ import annotations

import asyncio
import json
import logging
from asyncio import windows_events, windows_utils
from collections.abc import Awaitable, Callable
from typing import Any, cast

import win32api
import win32con
import win32file
import win32pipe
import win32security

from ..core.jobs import belongs_to_agent

log = logging.getLogger("nexus2.host")
LIMIT = 64 * 1024 * 1024
Message = dict[str, Any]
Serve = Callable[["Line"], Awaitable[None]]


class Line:
    """One connection."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader = reader
        self.writer = writer

    def write(self, message: Message) -> None:
        if not self.writer.is_closing():
            self.writer.write(json.dumps(message, ensure_ascii=False).encode() + b"\n")

    async def read(self) -> Message | None:
        try:
            line = await self.reader.readline()
        except (OSError, ValueError):
            return None
        if not line.endswith(b"\n"):
            return None
        return cast(Message, json.loads(line))

    def close(self) -> None:
        self.writer.close()


def only_this_user() -> Any:
    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    user = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
    attributes = win32security.SECURITY_ATTRIBUTES()
    attributes.SECURITY_DESCRIPTOR = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
        f"D:P(A;;GA;;;{win32security.ConvertSidToStringSid(user)})", win32security.SDDL_REVISION_1
    )
    return attributes


_Base: Any = windows_events.PipeServer


class _Server(_Base):  # type: ignore[misc]
    """asyncio lets everybody read from its pipes. This one belongs to the user."""

    def _server_pipe_handle(self, first: bool) -> Any:
        if self.closed():
            return None
        flags = win32pipe.PIPE_ACCESS_DUPLEX | win32file.FILE_FLAG_OVERLAPPED
        if first:
            flags |= 0x00080000  # FILE_FLAG_FIRST_PIPE_INSTANCE: the name cannot have been taken before
        handle: Any = win32pipe.CreateNamedPipe(
            self._address, flags,
            win32pipe.PIPE_TYPE_BYTE | win32pipe.PIPE_READMODE_BYTE | 0x8,  # nobody from another computer
            win32pipe.PIPE_UNLIMITED_INSTANCES, 65536, 65536, 0, only_this_user(),
        )  # fmt: skip
        wrapped = windows_utils.PipeHandle(handle.Detach())
        self._free_instances.add(wrapped)
        return wrapped


async def serve(name: str, handler: Serve) -> Any:
    loop: Any = asyncio.get_running_loop()
    tasks: set[asyncio.Task[None]] = set()

    def connected(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.create_task(_greet(handler, reader, writer))
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    def factory() -> asyncio.StreamReaderProtocol:
        return asyncio.StreamReaderProtocol(asyncio.StreamReader(limit=LIMIT, loop=loop), connected, loop=loop)

    events: Any = windows_events
    events.PipeServer = _Server  # `start_serving_pipe` has no other way to name the class
    try:
        [server] = await loop.start_serving_pipe(factory, name)
    finally:
        events.PipeServer = _Base
    return server


async def _greet(handler: Serve, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    line = Line(reader, writer)
    try:
        pid = win32pipe.GetNamedPipeClientProcessId(writer.get_extra_info("pipe").handle)
        if belongs_to_agent(pid):
            log.warning("a process of an agent wanted to give orders, refused")
            return
        await handler(line)
    except Exception:
        log.exception("a connection has failed")
    finally:
        line.close()


async def connect(name: str) -> Line:
    """Raises `FileNotFoundError` if nobody is there."""
    loop: Any = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=LIMIT, loop=loop)
    protocol = asyncio.StreamReaderProtocol(reader, loop=loop)
    transport, _ = await loop.create_pipe_connection(lambda: protocol, name)
    return Line(reader, asyncio.StreamWriter(transport, protocol, reader, loop))
