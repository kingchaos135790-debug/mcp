"""Locate the interactive FL applications and ask the desktop shell to open them."""

import os
from pathlib import Path

import pythoncom
import pywintypes
import win32con
import win32gui
import win32process
import win32ts
from win32com.client import dynamic

from .locking import current_dispatch
from .media.files import existing
from .media.process import FL_EXE
from .media.window import FL_NAMES

LOOPMIDI_EXE = Path(os.getenv("FL_MCP_LOOPMIDI_EXECUTABLE", r"E:\Software\FLStudio\loopMIDI\loopMIDI.exe"))
_NAMES = {"FL Studio": FL_NAMES, "loopMIDI": {"loopmidi.exe"}}


def _open_on_desktop(path: Path) -> None:
    # Delegate to the user's Explorer. Direct children inherit the node's
    # elevation and its kill-on-close job, including during an MCP restart.
    windows = dynamic.Dispatch("Shell.Application").Windows()
    desktop = windows.FindWindowSW(0, 0, 8, 0, 1)  # SWC_DESKTOP, SWFO_NEEDDISPATCH
    if desktop is None:
        raise RuntimeError("No Windows Explorer desktop found. Sign in and start Explorer.")
    shell = desktop.Document.Application
    dispatch = current_dispatch.get()
    if dispatch and dispatch.cancelled.is_set():
        raise RuntimeError("FL request cancelled before launch.")
    shell.ShellExecute(str(path), "", str(path.parent), "open", 1)


class DesktopApps:
    def running(self, app: str) -> set[int]:
        """Return only PIDs in this node's session, independent of install paths."""
        names = _NAMES[app]
        try:
            session = win32ts.ProcessIdToSessionId(os.getpid())
            rows = win32ts.WTSEnumerateProcesses(win32ts.WTS_CURRENT_SERVER_HANDLE, 1, 0)
        except pywintypes.error as exc:
            raise RuntimeError(f"Cannot inspect {app} processes. Check the Windows session.") from exc
        return {pid for sid, pid, name, _ in rows if sid == session and name and name.casefold() in names}

    def dismiss_welcome(self, pid: int) -> bool:
        """Dismiss only the blocking welcome wizard of a newly launched FL process."""
        wizard = win32gui.FindWindow("TWelcomeWizard", "Welcome to FL Studio")
        if not wizard or win32process.GetWindowThreadProcessId(wizard)[1] != pid:
            return False
        owner = win32gui.GetWindow(wizard, win32con.GW_OWNER)
        if (
            not owner or win32gui.GetClassName(owner) != "TFruityLoopsMainForm"
            or win32process.GetWindowThreadProcessId(owner)[1] != pid
            or win32gui.IsWindowEnabled(owner)
            or not win32gui.IsWindowVisible(wizard)
            or not win32gui.IsWindowEnabled(wizard)
        ):
            return False
        dispatch = current_dispatch.get()
        if dispatch and dispatch.cancelled.is_set():
            raise RuntimeError("FL request cancelled before closing the welcome screen.")
        win32gui.PostMessage(wizard, win32con.WM_CLOSE, 0, 0)
        return True

    def launch(self, app: str) -> None:
        names = _NAMES[app]
        if app == "FL Studio":
            path, setting = FL_EXE, "FL_MCP_EXECUTABLE"
        else:
            path, setting = LOOPMIDI_EXE, "FL_MCP_LOOPMIDI_EXECUTABLE"
        try:
            if not path.is_absolute() or path.name.casefold() not in names:
                raise ValueError("Unexpected executable path")
            path = existing(path, {".exe"})
            if path.name.casefold() not in names:
                raise ValueError("Unexpected executable target")
        except (OSError, ValueError) as exc:
            raise RuntimeError(
                f"Set {setting} to the absolute local path of the installed {app} executable."
            ) from exc

        try:
            pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
            try:
                _open_on_desktop(path)
            finally:
                pythoncom.CoUninitialize()
        except (pywintypes.com_error, pywintypes.error, AttributeError, OSError) as exc:
            raise RuntimeError(
                f"Explorer could not launch {app}. Check your desktop session or start {app} manually."
            ) from exc
