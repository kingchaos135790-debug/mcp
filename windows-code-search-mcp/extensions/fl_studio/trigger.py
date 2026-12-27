"""Send FL Studio's repeat-last-script shortcut only to a verified foreground host."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from pathlib import Path

import psutil


class _KeyboardInput(ctypes.Structure):
    _fields_ = [
        ("vk", wintypes.WORD),
        ("scan", wintypes.WORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("extra", ctypes.c_size_t),
    ]


class _Payload(ctypes.Union):
    # INPUT includes a MOUSEINPUT in the same union, even for a keyboard event.
    _fields_ = [
        ("keyboard", _KeyboardInput),
        ("mouse", ctypes.c_byte * (32 if ctypes.sizeof(ctypes.c_void_p) == 8 else 24)),
    ]


class _Input(ctypes.Structure):
    _fields_ = [("kind", wintypes.DWORD), ("payload", _Payload)]


def send_shortcut(script_pid: int | None) -> str | None:
    """Return a reason if the previous ComposeWithLLM host cannot receive the keys."""
    if not script_pid:
        return "Run ComposeWithLLM manually once in the target Piano roll."
    import win32api
    import win32con
    import win32gui
    import win32process

    try:
        window = win32gui.GetForegroundWindow()
        if not window:
            return "No foreground window."
        _, pid = win32process.GetWindowThreadProcessId(window)
        if pid != script_pid or Path(psutil.Process(pid).exe()).name.casefold() != "fl64.exe":
            return "Focus the FL Studio instance where you last ran ComposeWithLLM."
        keys = (win32con.VK_CONTROL, win32con.VK_MENU, ord("Y"))
        for vk in (*keys, win32con.VK_SHIFT, win32con.VK_LWIN, win32con.VK_RWIN):
            if win32api.GetAsyncKeyState(vk) & 0x8000:
                return "Release modifier keys and Y first."

        events = (_Input * 6)()
        for event, vk in zip(events, (*keys, *reversed(keys))):
            event.kind = 1  # INPUT_KEYBOARD
            event.payload.keyboard.vk = vk
        for event in events[3:]:
            event.payload.keyboard.flags = win32con.KEYEVENTF_KEYUP

        send = ctypes.windll.user32.SendInput
        if win32gui.GetForegroundWindow() != window:
            return "Foreground window changed."
        if send(len(events), events, ctypes.sizeof(_Input)) != len(events):
            return "Windows did not deliver the complete shortcut."
    except (OSError, win32api.error, psutil.Error) as exc:
        return f"Could not verify or send the shortcut ({exc})."
    return None
