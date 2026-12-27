"""Window-specific FL screenshots with checked, foreground-only input."""
from dataclasses import dataclass
from io import BytesIO
import base64
from pathlib import Path
import time
from uuid import uuid4

import psutil
import pywintypes
import win32con
import win32gui
import win32process
from PIL import ImageGrab, Image

from extensions.computer_use import native
from extensions.computer_use.gate import desktop_gate
from extensions.computer_use.session import Frame, _screen, _verify_near_point
from ..locking import current_dispatch

FL_NAMES = {"fl64.exe", "fl64 (scaled).exe", "fl.exe"}
MAX_AGE = 90
MAX_SNAPSHOTS = 2
FOCUS_TIMEOUT = 0.5
FOCUS_POLL_INTERVAL = 0.02


def identity(hwnd):
    if not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd):
        raise ValueError("FL window is not visible or no longer exists")
    _, pid = win32process.GetWindowThreadProcessId(hwnd)
    process = psutil.Process(pid)
    if Path(process.exe()).name.casefold() not in FL_NAMES:
        raise ValueError("Window does not belong to FL Studio")
    return pid, process.create_time()


def windows():
    rows = []

    def visit(hwnd, _):
        try:
            pid, _ = identity(hwnd)
            rows.append({"hwnd": hwnd, "title": win32gui.GetWindowText(hwnd), "pid": pid,
                         "minimized": bool(win32gui.IsIconic(hwnd)),
                         "foreground": win32gui.GetForegroundWindow() == hwnd})
        except (ValueError, OSError, pywintypes.error, psutil.Error):
            pass
        return True

    win32gui.EnumWindows(visit, None)
    return {"windows": rows}


def _cancelled():
    dispatch = current_dispatch.get()
    return dispatch.cancelled if dispatch else None


def _check_cancel():
    cancelled = _cancelled()
    if cancelled is not None and cancelled.is_set():
        raise RuntimeError("Cancelled before input")


@dataclass
class Snapshot:
    hwnd: int
    identity: tuple
    origin: tuple
    size: tuple
    rendered: tuple
    expires: float
    original: Image.Image
    focus: tuple[int, int] | None


class FLWindow:
    def __init__(self):
        self.snapshots = {}

    def _geometry(self, hwnd):
        if win32gui.IsIconic(hwnd):
            raise ValueError("Restore the minimized window before capturing")
        x1, y1, x2, y2 = win32gui.GetClientRect(hwnd)
        return win32gui.ClientToScreen(hwnd, (0, 0)), (x2-x1, y2-y1)

    def capture(self, hwnd, max_width=1600, max_height=1200):
        if not 320 <= max_width <= 2400 or not 240 <= max_height <= 1600:
            raise ValueError("Invalid capture size")
        with desktop_gate(_cancelled()), native.physical_pixels():
            native.require_input()
            ident = identity(hwnd)
            origin, size = self._geometry(hwnd)
            if min(size) <= 0 or size[0]*size[1] > 32_000_000:
                raise ValueError("Unsupported FL window dimensions")
            foreground = win32gui.GetForegroundWindow() == hwnd
            focus = native.keyboard_focus() if foreground else None
            original = ImageGrab.grab(window=hwnd).convert("RGB")
            if original.size != size:
                raise RuntimeError("Capture does not match client geometry; use the desktop screenshot")
            if not original.getbbox():
                raise RuntimeError("Window capture returned a black frame; use a foreground screenshot")
            if self._geometry(hwnd) != (origin, size) or identity(hwnd) != ident:
                raise RuntimeError("Window changed while capturing")
            if foreground and (win32gui.GetForegroundWindow() != hwnd or native.keyboard_focus() != focus):
                raise RuntimeError("Foreground or focus changed while capturing")
            im = original.copy()
            im.thumbnail((max_width, max_height), Image.Resampling.LANCZOS)
            key = uuid4().hex
            now = time.monotonic()
            self.snapshots = {k:v for k,v in self.snapshots.items() if v.expires > now}
            while len(self.snapshots) >= MAX_SNAPSHOTS:
                self.snapshots.pop(next(iter(self.snapshots)))
            self.snapshots[key] = Snapshot(hwnd, ident, origin, size, im.size, now+MAX_AGE,
                                           original, focus)
            out = BytesIO()
            im.save(out, format="PNG")
            return {
                "capture_id":key, "hwnd":hwnd, "title":win32gui.GetWindowText(hwnd),
                "width":im.width, "height":im.height, "foreground":foreground,
            }, base64.b64encode(out.getvalue()).decode("ascii")

    def activate(self, hwnd):
        with desktop_gate(_cancelled()), native.physical_pixels():
            native.require_input()
            original = identity(hwnd)
            _check_cancel()
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
                _check_cancel()
                if identity(hwnd) != original:
                    raise ValueError("Window changed during restore")

            # A plugin may release the foreground asynchronously. Request it
            # only once, then check the actual window even if Win32 reported failure.
            request_error = None
            try:
                win32gui.SetForegroundWindow(hwnd)
            except pywintypes.error as exc:
                request_error = exc

            deadline = time.monotonic() + FOCUS_TIMEOUT
            while True:
                _check_cancel()
                if identity(hwnd) != original:
                    raise ValueError("Window changed during activation")
                if win32gui.GetForegroundWindow() == hwnd and not win32gui.IsIconic(hwnd):
                    return {"hwnd": hwnd, "foreground": True}
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RuntimeError(
                        "Could not confirm foreground access; focus FL Studio manually"
                    ) from request_error
                time.sleep(min(remaining, FOCUS_POLL_INTERVAL))

    def _require(self, key):
        s = self.snapshots.pop(key, None)
        if s is None or s.expires < time.monotonic():
            raise ValueError("Capture is missing, expired or already used; capture again")
        self._verify(s)
        return s

    def _verify(self, s, keyboard=False):
        _check_cancel()
        native.require_input()
        if time.monotonic() >= s.expires:
            raise ValueError("Capture expired")
        if identity(s.hwnd) != s.identity or self._geometry(s.hwnd) != (s.origin, s.size):
            raise ValueError("Window changed since capture")
        if win32gui.GetForegroundWindow() != s.hwnd:
            raise ValueError("FL is not foreground; no input sent")
        if keyboard and (not s.focus or native.keyboard_focus() != s.focus):
            raise ValueError("Keyboard focus changed; capture the focused input field again")

    def _point(self, s, x, y):
        frame = Frame((*s.origin, *s.size), (s.hwnd, s.identity[0]), s.original,
                      s.rendered, s.expires)
        point = frame.point(x, y)
        self._check_target(s, point)
        return point

    def _check_target(self, s, point):
        if native.point_target(*point) != (s.hwnd, s.identity[0]):
            raise ValueError("Another window covers the requested coordinate")

    def _check_pixels(self, s, point):
        geometry, foreground, image = _screen()
        if foreground != (s.hwnd, s.identity[0]):
            raise ValueError("Foreground changed")
        left, top = s.origin[0]-geometry[0], s.origin[1]-geometry[1]
        right, bottom = left+s.size[0], top+s.size[1]
        # The complete client must be visible within the virtual desktop for
        # reliable coordinate validation. A partly offscreen client is rejected.
        if left < 0 or top < 0 or right > image.width or bottom > image.height:
            raise ValueError("FL window is partly offscreen; reposition it and capture again")
        fresh = image.crop((left, top, right, bottom))
        frame = Frame((*s.origin, *s.size), foreground, s.original, s.rendered, s.expires)
        _verify_near_point(frame, fresh, *point)

    def pointer(self, key, action, x, y, end_x=None, end_y=None, before=None):
        if action not in ("click", "double_click", "right_click", "drag"):
            raise ValueError("Unknown pointer action")
        with desktop_gate(_cancelled()), native.physical_pixels():
            s = self._require(key)
            if before:
                before()
            start = self._point(s, x, y)
            end = self._point(s, end_x, end_y) if action == "drag" else start
            self._check_pixels(s, start)
            if action == "drag":
                self._check_pixels(s, end)
                native.drag(start, end, lambda: self._verify(s),
                            lambda point: self._check_target(s, point))
            else:
                def verify():
                    self._verify(s)
                    self._check_target(s, start)
                native.click(*start, "right" if action == "right_click" else "left",
                             2 if action == "double_click" else 1, verify)
            return {"sent":action, "verify_with_new_capture":True}

    def keys(self, key, shortcut):
        keys = native.parse_shortcut(shortcut)
        with desktop_gate(_cancelled()), native.physical_pixels():
            s = self._require(key)
            native.shortcut(keys, lambda: self._verify(s, keyboard=True))
            return {"sent":shortcut, "verify_with_new_capture":True}

    def text(self, key, value):
        native.validate_text(value)
        with desktop_gate(_cancelled()), native.physical_pixels():
            s = self._require(key)
            native.type_text(value, lambda: self._verify(s, keyboard=True))
            return {"sent_characters":len(value), "verify_with_new_capture":True}
