"""Checked Win32 operations on the ordinary interactive desktop (physical pixels)."""
from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
from contextlib import contextmanager

import win32con
import win32gui
import win32process

U = c.WinDLL("user32", use_last_error=True)
K = c.WinDLL("kernel32", use_last_error=True)


def _bind(dll, name, result, *args):
    fn = getattr(dll, name)
    fn.restype = result
    fn.argtypes = args
    return fn


_get_station = _bind(U, "GetProcessWindowStation", w.HANDLE)
_get_thread_desktop = _bind(U, "GetThreadDesktop", w.HANDLE, w.DWORD)
_current_thread_id = _bind(K, "GetCurrentThreadId", w.DWORD)
_open_input_desktop = _bind(U, "OpenInputDesktop", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
_close_desktop = _bind(U, "CloseDesktop", w.BOOL, w.HANDLE)
_object_info = _bind(U, "GetUserObjectInformationW", w.BOOL, w.HANDLE, c.c_int,
                     c.c_void_p, w.DWORD, c.POINTER(w.DWORD))
_set_dpi = _bind(U, "SetThreadDpiAwarenessContext", w.HANDLE, w.HANDLE)
_get_cursor = _bind(U, "GetCursorPos", w.BOOL, c.POINTER(w.POINT))
_set_cursor = _bind(U, "SetCursorPos", w.BOOL, c.c_int, c.c_int)
_get_metric = _bind(U, "GetSystemMetrics", c.c_int, c.c_int)
_monitor_at = _bind(U, "MonitorFromPoint", w.HANDLE, w.POINT, w.DWORD)
_key_state = _bind(U, "GetAsyncKeyState", c.c_short, c.c_int)


class MouseInput(c.Structure):
    _fields_ = [("dx", w.LONG), ("dy", w.LONG), ("mouseData", w.DWORD),
                ("dwFlags", w.DWORD), ("time", w.DWORD), ("dwExtraInfo", c.c_size_t)]


class KeyboardInput(c.Structure):
    _fields_ = [("vk", w.WORD), ("scan", w.WORD), ("flags", w.DWORD),
                ("time", w.DWORD), ("extra", c.c_size_t)]


class InputPayload(c.Union):
    _fields_ = [("mi", MouseInput), ("ki", KeyboardInput)]


class Input(c.Structure):
    _anonymous_ = ("payload",)
    _fields_ = [("type", w.DWORD), ("payload", InputPayload)]


def mouse_input(flag):
    return Input(0, InputPayload(mi=MouseInput(dwFlags=flag)))


def keyboard_input(vk=0, scan=0, flags=0):
    return Input(1, InputPayload(ki=KeyboardInput(vk=vk, scan=scan, flags=flags)))


_send_input = _bind(U, "SendInput", w.UINT, w.UINT, c.POINTER(Input), c.c_int)


def _error(operation):
    return RuntimeError(
        f"{operation} failed (Windows error {c.get_last_error()}). "
        "Check that the PC is unlocked, the target is visible and at an allowed integrity level."
    )


@contextmanager
def physical_pixels():
    # Per-monitor v2 prevents logical/physical scaling mismatches.
    previous = _set_dpi(c.c_void_p(-4))
    if not previous:
        raise _error("SetThreadDpiAwarenessContext")
    try:
        yield
    finally:
        _set_dpi(previous)


def _name(handle):
    if not handle:
        return None
    buffer = c.create_unicode_buffer(256)
    needed = w.DWORD()
    if not _object_info(handle, 2, buffer, c.sizeof(buffer), c.byref(needed)):
        return None
    return buffer.value


def cursor():
    p = w.POINT()
    c.set_last_error(0)
    if not _get_cursor(c.byref(p)):
        raise _error("GetCursorPos")
    return p.x, p.y


def input_status():
    station = _name(_get_station())
    desktop = _name(_get_thread_desktop(_current_thread_id()))
    handle = _open_input_desktop(0, False, 1)  # DESKTOP_READOBJECTS
    try:
        active = _name(handle)
    finally:
        if handle:
            _close_desktop(handle)
    ready = station == "WinSta0" and desktop == active == "Default"
    detail = None
    try:
        with physical_pixels():
            pos = cursor() if ready else None
    except RuntimeError as exc:
        ready, pos, detail = False, None, str(exc)
    return {"ready": ready, "window_station": station, "desktop": desktop,
            "input_desktop": active, "cursor": pos,
            "detail": detail or (None if ready else "No ordinary interactive input desktop; unlock the PC.")}


def require_input():
    status = input_status()
    if not status["ready"]:
        raise RuntimeError(status["detail"])


def geometry():
    return tuple(_get_metric(i) for i in (76, 77, 78, 79))  # virtual desktop


def _identity(hwnd):
    if not hwnd:
        return (0, 0)
    return hwnd, win32process.GetWindowThreadProcessId(hwnd)[1]


def foreground():
    return _identity(win32gui.GetForegroundWindow())


def point_target(x, y):
    if not _monitor_at(w.POINT(x, y), 0):
        raise ValueError("Point is outside the physical monitors")
    hwnd = win32gui.WindowFromPoint((x, y))
    if not hwnd:
        raise ValueError("No visible window at point")
    return _identity(win32gui.GetAncestor(hwnd, win32con.GA_ROOT))


_BUTTONS = {"left": (0x0002, 0x0004), "right": (0x0008, 0x0010),
            "middle": (0x0020, 0x0040)}


def click(x, y, button, clicks, verify):
    """Send checked input; verify is called before movement and immediately before injection."""
    if button not in _BUTTONS or clicks not in (1, 2):
        raise ValueError("Use left/right/middle and one or two clicks")
    require_input()
    # Do not interfere with a button or modifier held by the user.
    if any(_key_state(key) & 0x8000 for key in (1, 2, 4, 0x10, 0x11, 0x12, 0x5b, 0x5c)):
        raise RuntimeError("Release mouse buttons and modifier keys before clicking")
    verify()
    c.set_last_error(0)
    if not _set_cursor(x, y):
        raise _error("SetCursorPos")
    require_input()
    verify()
    _unheld()
    if cursor() != (x, y):
        raise RuntimeError("Cursor could not reach the target (clipped or moved); no click sent")
    down, up = _BUTTONS[button]
    events = (Input * (2 * clicks))(
        *(mouse_input(flag) for flag in (down, up) * clicks)
    )
    c.set_last_error(0)
    sent = _send_input(len(events), events, c.sizeof(Input))
    if sent != len(events):
        error = _error(f"SendInput accepted {sent}/{len(events)} events")
        if sent % 2:
            # Best-effort release of our own partially inserted press.
            release = mouse_input(up)
            _send_input(1, c.byref(release), c.sizeof(Input))
        raise error
    return sent


class GuiThreadInfo(c.Structure):
    _fields_ = [("cbSize", w.DWORD), ("flags", w.DWORD),
                ("active", w.HWND), ("focus", w.HWND), ("capture", w.HWND),
                ("menu_owner", w.HWND), ("move_size", w.HWND),
                ("caret", w.HWND), ("caret_rect", w.RECT)]


_gui_info = _bind(U, "GetGUIThreadInfo", w.BOOL, w.DWORD, c.POINTER(GuiThreadInfo))


def keyboard_focus():
    info = GuiThreadInfo()
    info.cbSize = c.sizeof(info)
    if not _gui_info(0, c.byref(info)):
        raise _error("GetGUIThreadInfo")
    return _identity(info.focus)


_MODS = {"CTRL": 0x11, "SHIFT": 0x10, "ALT": 0x12}
_KEYS = {"ENTER": 0x0D, "ESC": 0x1B, "TAB": 0x09, "SPACE": 0x20,
         "BACKSPACE": 0x08, "DELETE": 0x2E, "UP": 0x26, "DOWN": 0x28,
         "LEFT": 0x25, "RIGHT": 0x27, "HOME": 0x24, "END": 0x23,
         "PAGEUP": 0x21, "PAGEDOWN": 0x22}
_KEYS.update({f"F{i}": 0x6F+i for i in range(1, 13)})
_KEYS.update({k: ord(k) for k in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"})
_EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2E}


def parse_shortcut(shortcut):
    parts = shortcut.upper().split("+")
    if not 1 <= len(parts) <= 4 or len(set(parts)) != len(parts):
        raise ValueError("Invalid shortcut")
    if any(p not in _MODS for p in parts[:-1]) or parts[-1] not in _KEYS:
        raise ValueError("Unsupported shortcut; use CTRL/SHIFT/ALT and a supported key")
    return [_MODS[p] for p in parts[:-1]] + [_KEYS[parts[-1]]]


def _unheld():
    if any(_key_state(k) & 0x8000 for k in (1, 2, 4, 0x10, 0x11, 0x12, 0x5b, 0x5c)):
        raise RuntimeError("Release mouse buttons and modifier keys before input")


def _checked_keys(events, release_for, verify):
    require_input()
    _unheld()
    verify()
    data = (Input * len(events))(*events)
    c.set_last_error(0)
    sent = _send_input(len(data), data, c.sizeof(Input))
    if sent != len(data):
        error = _error(f"SendInput accepted {sent}/{len(data)} keyboard events")
        # Release only the event(s) pressed by our successfully inserted prefix.
        releases = release_for(sent)
        if releases:
            release = (Input * len(releases))(*releases)
            _send_input(len(release), release, c.sizeof(Input))
        raise error
    return sent


def shortcut(keys, verify):
    if any(_key_state(vk) & 0x8000 for vk in keys):
        raise RuntimeError("Release shortcut keys before input")
    def key(vk, up=False):
        return keyboard_input(vk=vk, flags=(1 if vk in _EXTENDED else 0) | (2 if up else 0))
    events = [key(vk) for vk in keys] + [key(vk, True) for vk in reversed(keys)]
    def releases(sent):
        held = keys[:sent] if sent <= len(keys) else keys[:2*len(keys)-sent]
        return [key(vk, True) for vk in reversed(held)]
    return _checked_keys(events, releases, verify)


def validate_text(value):
    if not 1 <= len(value) <= 1024 or any(ord(ch) < 32 or 0x7f <= ord(ch) < 0xa0 for ch in value):
        raise ValueError("Use 1-1024 printable characters; send special keys separately")
    return value.encode("utf-16-le", errors="strict")


def type_text(value, verify):
    validate_text(value)
    sent = 0
    # Recheck focus and cancellation before each small chunk; preserve surrogate pairs.
    for i in range(0, len(value), 16):
        chunk = value[i:i+16].encode("utf-16-le")
        units = [int.from_bytes(chunk[j:j+2], "little") for j in range(0, len(chunk), 2)]
        events = [keyboard_input(scan=u, flags=4 | up) for u in units for up in (0, 2)]
        def releases(count):
            return [keyboard_input(scan=units[count//2], flags=6)] if count % 2 else []
        sent += _checked_keys(events, releases, verify)
    return sent

def drag(start, end, verify, check_point):
    """Drag between checked points while preserving button ownership on errors."""
    import time
    require_input()
    _unheld()
    verify()
    check_point(start)
    if not _set_cursor(*start) or cursor() != start:
        raise _error("SetCursorPos")
    verify()
    check_point(start)
    down, up = mouse_input(0x0002), mouse_input(0x0004)
    if _send_input(1, c.byref(down), c.sizeof(Input)) != 1:
        raise _error("SendInput drag press")
    try:
        for i in range(1, 13):
            verify()
            point = tuple(round(a + (b-a)*i/12) for a,b in zip(start,end))
            check_point(point)
            if not _set_cursor(*point) or cursor() != point:
                raise _error("SetCursorPos during drag")
            time.sleep(.025)
    finally:
        if _send_input(1, c.byref(up), c.sizeof(Input)) != 1:
            raise _error("SendInput drag release")
    return 2
