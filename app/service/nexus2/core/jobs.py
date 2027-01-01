"""Whether a process belongs to an agent.

An agent runs as the same Windows user as the window, so the system itself cannot tell them apart. What can be told:
every agent and all it starts live in a job whose name begins with PREFIX (the host sees to that). Windows lists the
names of jobs only through NtQueryDirectoryObject.
"""

from __future__ import annotations

import ctypes
import os
from collections.abc import Iterator
from ctypes import wintypes
from typing import Any

import pywintypes
import win32api
import win32con
import win32job
import win32process

PREFIX = "NEXUS2-agent-"
_DIRECTORY_QUERY = 1
_JOB_QUERY = 4
_ntdll = ctypes.WinDLL("ntdll")
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


class _Unicode(ctypes.Structure):
    _fields_ = (("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT), ("Buffer", ctypes.c_wchar_p))


class _Attributes(ctypes.Structure):
    _fields_ = (
        ("Length", wintypes.ULONG), ("RootDirectory", wintypes.HANDLE), ("ObjectName", ctypes.POINTER(_Unicode)),
        ("Attributes", wintypes.ULONG), ("SecurityDescriptor", ctypes.c_void_p), ("Quality", ctypes.c_void_p),
    )  # fmt: skip


class _Entry(ctypes.Structure):
    _fields_ = (("Name", _Unicode), ("TypeName", _Unicode))


class _ProcessEntry(ctypes.Structure):
    _fields_ = (
        ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    )  # fmt: skip


_ntdll.NtOpenDirectoryObject.argtypes = (
    ctypes.POINTER(wintypes.HANDLE), wintypes.DWORD, ctypes.POINTER(_Attributes),
)  # fmt: skip
_ntdll.NtQueryDirectoryObject.argtypes = (
    wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG, wintypes.BOOLEAN, wintypes.BOOLEAN,
    ctypes.POINTER(wintypes.ULONG), ctypes.POINTER(wintypes.ULONG),
)  # fmt: skip
_ntdll.NtClose.argtypes = (wintypes.HANDLE,)
_kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
_kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
_kernel32.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ProcessEntry))
_kernel32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ProcessEntry))
_kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)


def agent_jobs() -> list[str]:
    """Names of all jobs of agents in this session of Windows."""
    path = f"\\Sessions\\{_session()}\\BaseNamedObjects"
    name = _Unicode(len(path) * 2, len(path) * 2 + 2, path)
    attributes = _Attributes(ctypes.sizeof(_Attributes), None, ctypes.pointer(name), 0x40, None, None)
    directory = wintypes.HANDLE()
    if status := _ntdll.NtOpenDirectoryObject(
        ctypes.byref(directory), _DIRECTORY_QUERY, ctypes.byref(attributes)
    ):  # fmt: skip
        raise OSError(f"the names of the jobs cannot be read: 0x{status & 0xFFFFFFFF:08x}")
    found: list[str] = []
    buffer = ctypes.create_string_buffer(4096)
    context, length = wintypes.ULONG(0), wintypes.ULONG(0)
    try:
        while True:
            status = _ntdll.NtQueryDirectoryObject(
                directory, buffer, len(buffer), True, False, ctypes.byref(context), ctypes.byref(length)
            )
            if status:  # STATUS_NO_MORE_ENTRIES
                return found
            entry = _Entry.from_buffer(buffer)
            if entry.TypeName.Buffer == "Job" and (entry.Name.Buffer or "").startswith(PREFIX):
                found.append(f"Local\\{entry.Name.Buffer}")
    finally:
        _ntdll.NtClose(directory)


def _session() -> int:
    session = wintypes.DWORD()
    if not _kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session)):
        raise ctypes.WinError(ctypes.get_last_error())
    return session.value


def _parents() -> dict[int, int]:
    snapshot = _kernel32.CreateToolhelp32Snapshot(2, 0)
    entry, parents = _ProcessEntry(), {}
    entry.dwSize = ctypes.sizeof(_ProcessEntry)
    try:
        more = _kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            parents[entry.th32ProcessID] = entry.th32ParentProcessID
            more = _kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        _kernel32.CloseHandle(snapshot)
    return parents


def _family(pid: int) -> Iterator[int]:
    """Handles of a process and everything it descends from. A number that was given away again ends the line."""
    parents, seen, younger = _parents(), set[int](), None
    while pid and pid not in seen:
        seen.add(pid)
        try:
            handle = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        except pywintypes.error:
            return
        born = win32process.GetProcessTimes(handle)["CreationTime"]
        if younger is not None and born > younger:
            return
        yield handle
        younger, pid = born, parents.get(pid, 0)


def belongs_to_agent(pid: int) -> bool:
    jobs: list[Any] = []
    for name in agent_jobs():
        jobs.append(win32job.OpenJobObject(_JOB_QUERY, False, name))  # type: ignore[func-returns-value]
    return bool(jobs) and any(win32job.IsProcessInJob(process, job) for process in _family(pid) for job in jobs)
