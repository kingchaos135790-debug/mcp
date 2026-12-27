"""Minimal WinMM output for the FL Studio controller's single trigger message."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import sys


class _MidiOutCaps(ctypes.Structure):
    _fields_ = [
        ("manufacturer", wintypes.WORD),
        ("product", wintypes.WORD),
        ("version", wintypes.DWORD),
        ("name", wintypes.WCHAR * 32),
        ("technology", wintypes.WORD),
        ("voices", wintypes.WORD),
        ("notes", wintypes.WORD),
        ("channel_mask", wintypes.WORD),
        ("support", wintypes.DWORD),
    ]


def _check(code: int, operation: str) -> None:
    if code:
        raise RuntimeError(f"WinMM {operation} failed with MIDI error {code}")


class WindowsMidi:
    """Resolve the designated port on each call to tolerate loopMIDI restarts."""

    @staticmethod
    def _library():
        if sys.platform != "win32":
            raise RuntimeError("The FL Studio MIDI bridge requires a Windows node.")
        return ctypes.windll.winmm

    def ports(self) -> dict[int, str]:
        library = self._library()
        ports = {}
        for index in range(library.midiOutGetNumDevs()):
            caps = _MidiOutCaps()
            result = library.midiOutGetDevCapsW(
                ctypes.c_size_t(index), ctypes.byref(caps), ctypes.sizeof(caps)
            )
            _check(result, "midiOutGetDevCapsW")
            ports[index] = caps.name
        return ports

    def trigger(self, index: int) -> None:
        library = self._library()
        handle = wintypes.HANDLE()
        _check(library.midiOutOpen(ctypes.byref(handle), index, 0, 0, 0), "midiOutOpen")
        try:
            # The FL controller consumes Note On, note 127, velocity 127.
            _check(library.midiOutShortMsg(handle, 0x7F7F90), "midiOutShortMsg")
        finally:
            library.midiOutClose(handle)
