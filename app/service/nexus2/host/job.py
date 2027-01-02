"""The Windows job an agent and everything it starts lives in.

The name begins with PREFIX, so that the service can tell an agent from the window (core/jobs.py). The job allows no
breakaway and is closed together with the host: an agent without a host does not exist.
"""

from __future__ import annotations

import ctypes
import subprocess
from ctypes import wintypes
from typing import Any

import pywintypes
import win32api
import win32con
import win32job
import win32process

from ..core.jobs import PREFIX

CREATE_SUSPENDED = 0x00000004
_ntdll = ctypes.WinDLL("ntdll")
_ntdll.NtResumeProcess.argtypes = (wintypes.HANDLE,)

Born = tuple[int, Any]
"""A process number and when it began: Windows gives numbers away again."""


class AgentJob:
    def __init__(self, name: str) -> None:
        self.name = f"Local\\{PREFIX}{name}"
        handle: Any = win32job.CreateJobObject(None, self.name)  # type: ignore[func-returns-value]
        if win32api.GetLastError() == 183:  # ERROR_ALREADY_EXISTS: somebody else would hold our processes
            raise RuntimeError(f"the job {self.name} exists already")
        self.handle = handle
        info = win32job.QueryInformationJobObject(self.handle, win32job.JobObjectExtendedLimitInformation)
        info["BasicLimitInformation"]["LimitFlags"] = win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(self.handle, win32job.JobObjectExtendedLimitInformation, info)

    def adopt(self, process: subprocess.Popen[bytes]) -> None:
        """Take in a process that was created suspended, then let it run. Nothing it starts can be outside."""
        handle = int(process._handle)  # type: ignore[attr-defined]
        try:
            win32job.AssignProcessToJobObject(self.handle, handle)
        except pywintypes.error:
            process.kill()
            raise
        if status := _ntdll.NtResumeProcess(handle):
            process.kill()
            raise OSError(f"the agent could not be resumed: 0x{status & 0xFFFFFFFF:08x}")

    def processes(self) -> set[Born]:
        found: set[Born] = set()
        for pid in win32job.QueryInformationJobObject(self.handle, win32job.JobObjectBasicProcessIdList):
            try:
                handle = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
                if win32process.GetExitCodeProcess(handle) == win32con.STILL_ACTIVE:
                    found.add((pid, win32process.GetProcessTimes(handle)["CreationTime"]))
            except pywintypes.error:  # gone in the meantime
                continue
        return found

    def kill(self, processes: set[Born]) -> None:
        """End single processes. Only members of the job are touched, whatever a number may stand for by now."""
        for pid, born in processes:
            try:
                handle = win32api.OpenProcess(
                    win32con.PROCESS_TERMINATE | win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid
                )
                same = win32process.GetProcessTimes(handle)["CreationTime"] == born
                if same and win32job.IsProcessInJob(handle, self.handle):
                    win32process.TerminateProcess(handle, 1)
            except pywintypes.error:
                continue

    def kill_all(self) -> None:
        win32job.TerminateJobObject(self.handle, 1)
