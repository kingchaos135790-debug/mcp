"""Own a Windows child process tree for exactly one node generation."""
from __future__ import annotations

import subprocess
import time

import win32api
import win32con
import win32event
import win32job
import win32process


class WindowsChild:
    """Assign the suspended child to a private job before it can spawn children."""

    def __init__(self, command: list[str], cwd: str):
        self.job = win32job.CreateJobObject(None, "")
        self.process = None
        self.pid = None
        thread = None
        inherited = []
        try:
            limits = win32job.QueryInformationJobObject(
                self.job, win32job.JobObjectExtendedLimitInformation
            )
            limits["BasicLimitInformation"]["LimitFlags"] |= (
                win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            )
            win32job.SetInformationJobObject(
                self.job, win32job.JobObjectExtendedLimitInformation, limits
            )
            startup = win32process.STARTUPINFO()
            startup.dwFlags |= win32con.STARTF_USESTDHANDLES
            current = win32api.GetCurrentProcess()
            for attr, std in (
                ("hStdInput", win32api.STD_INPUT_HANDLE),
                ("hStdOutput", win32api.STD_OUTPUT_HANDLE),
                ("hStdError", win32api.STD_ERROR_HANDLE),
            ):
                handle = win32api.DuplicateHandle(
                    current, win32api.GetStdHandle(std), current, 0, True,
                    win32con.DUPLICATE_SAME_ACCESS,
                )
                inherited.append(handle)
                setattr(startup, attr, handle)
            self.process, thread, self.pid, _ = win32process.CreateProcess(
                command[0], subprocess.list2cmdline(command), None, None, True,
                win32process.CREATE_SUSPENDED, None, cwd, startup,
            )
            win32job.AssignProcessToJobObject(self.job, self.process)
            win32process.ResumeThread(thread)
        except BaseException:
            # Assignment may have failed: the still-suspended process is ours.
            if self.process is not None:
                try:
                    win32api.TerminateProcess(self.process, 1)
                finally:
                    self.process.Close()
                    self.process = None
            self.job.Close()
            raise
        finally:
            if thread is not None:
                thread.Close()
            for handle in inherited:
                handle.Close()

    def wait(self, timeout: float) -> int | None:
        result = win32event.WaitForSingleObject(
            self.process, max(0, round(timeout * 1000))
        )
        if result == win32event.WAIT_TIMEOUT:
            return None
        if result != win32event.WAIT_OBJECT_0:
            raise RuntimeError(f"Unexpected child wait status {result}")
        return win32process.GetExitCodeProcess(self.process)

    def snapshot(self) -> dict:
        return win32job.QueryInformationJobObject(
            self.job, win32job.JobObjectBasicAccountingInformation
        )

    def close(self) -> None:
        try:
            # Kill only processes in this generation's private job.
            if self.snapshot()["ActiveProcesses"]:
                win32job.TerminateJobObject(self.job, 1)
                deadline = time.monotonic() + 5
                while self.snapshot()["ActiveProcesses"]:
                    if time.monotonic() >= deadline:
                        raise RuntimeError("Node process tree did not terminate")
                    time.sleep(0.05)
        finally:
            self.job.Close()
            self.process.Close()
