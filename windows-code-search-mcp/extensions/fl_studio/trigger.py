"""Send FL Studio's repeat-last-script shortcut to a verified foreground host."""
from __future__ import annotations

from pathlib import Path
import psutil
import pywintypes
import win32gui
import win32process

from extensions.computer_use import native
from extensions.computer_use.gate import desktop_gate
from .locking import current_dispatch


def send_shortcut(script_pid: int | None) -> str | None:
    """Return a reason if the previous ComposeWithLLM host cannot receive the keys."""
    if not script_pid:
        return "Run ComposeWithLLM manually once in the target Piano roll."
    dispatch = current_dispatch.get()
    cancelled = dispatch.cancelled if dispatch else None
    try:
        with desktop_gate(cancelled), native.physical_pixels():
            window = win32gui.GetForegroundWindow()
            if not window:
                return "No foreground window."
            _, pid = win32process.GetWindowThreadProcessId(window)
            process = psutil.Process(pid)
            if pid != script_pid or Path(process.exe()).name.casefold() not in (
                "fl64.exe", "fl64 (scaled).exe", "fl.exe",
            ):
                return "Focus the FL Studio instance where you last ran ComposeWithLLM."
            created = process.create_time()

            def verify():
                if cancelled is not None and cancelled.is_set():
                    raise RuntimeError("Piano roll request cancelled")
                if native.foreground() != (window, pid) or psutil.Process(pid).create_time() != created:
                    raise RuntimeError("Foreground window changed.")

            native.shortcut(native.parse_shortcut("CTRL+ALT+Y"), verify)
    except (OSError, RuntimeError, pywintypes.error, psutil.Error) as exc:
        return f"Could not verify or send the shortcut ({exc})."
    return None
