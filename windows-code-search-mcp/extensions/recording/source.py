"""Windows screen capture for the recorder. This source never sends input."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
import ctypes as c
from ctypes import wintypes as w
import struct
import threading

from PIL import Image, ImageGrab
import psutil
import win32con
import win32gui
import win32process

from extensions.computer_use import native


def _bind(dll, name, result, *args):
    fn = getattr(dll, name)
    fn.restype, fn.argtypes = result, args
    return fn


_gdi = c.WinDLL("gdi32", use_last_error=True)
_user = c.WinDLL("user32", use_last_error=True)
_is_hung = _bind(_user, "IsHungAppWindow", w.BOOL, w.HWND)
_get_dc = _bind(_user, "GetDC", w.HDC, w.HWND)
_release_dc = _bind(_user, "ReleaseDC", c.c_int, w.HWND, w.HDC)
_new_dc = _bind(_gdi, "CreateCompatibleDC", w.HDC, w.HDC)
_delete_dc = _bind(_gdi, "DeleteDC", w.BOOL, w.HDC)
_dib = _bind(_gdi, "CreateDIBSection", w.HBITMAP, w.HDC, c.c_void_p, w.UINT,
             c.POINTER(c.c_void_p), w.HANDLE, w.DWORD)
_delete = _bind(_gdi, "DeleteObject", w.BOOL, w.HGDIOBJ)
_select = _bind(_gdi, "SelectObject", w.HGDIOBJ, w.HDC, w.HGDIOBJ)
_blit = _bind(_gdi, "BitBlt", w.BOOL, w.HDC, c.c_int, c.c_int, c.c_int, c.c_int,
              w.HDC, c.c_int, c.c_int, w.DWORD)
_flush = _bind(_gdi, "GdiFlush", w.BOOL)
_COPY = 0x00CC0020 | 0x40000000  # SRCCOPY | CAPTUREBLT (include layered windows)


def _checked(value, operation):
    if not value:
        raise RuntimeError(f"{operation} failed during screen recording ({c.get_last_error()})")
    return value


@contextmanager
def _desktop_reader(area):
    """Reuse a top-down DIB. A region read copies only the requested pixels."""
    x, y, width, height = area
    with ExitStack() as resources:
        screen = _checked(_get_dc(None), "GetDC")
        resources.callback(_release_dc, None, screen)
        memory = _checked(_new_dc(screen), "CreateCompatibleDC")
        resources.callback(_delete_dc, memory)
        bits = c.c_void_p()
        header = struct.pack("<IiiHHIIiiII", 40, width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
        bitmap = _checked(_dib(screen, header, 0, c.byref(bits), None, 0), "CreateDIBSection")
        resources.callback(_delete, bitmap)
        old = _checked(_select(memory, bitmap), "SelectObject")
        resources.callback(_select, memory, old)
        buf = (c.c_ubyte * (width * height * 4)).from_address(_checked(bits.value, "DIB pixels"))

        def read():
            _checked(_blit(memory, 0, 0, width, height, screen, x, y, _COPY), "BitBlt")
            _checked(_flush(), "GdiFlush")
            # frombytes owns the resulting RGB pixels, independent of the next blit.
            return Image.frombytes("RGB", (width, height), memoryview(buf).cast("B"),
                                   "raw", "BGRX", 0, 1)
        yield read


def _window_state(hwnd):
    if not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd):
        raise RuntimeError("Recording window closed or hidden")
    # A child may keep its visible style when its host is minimized.
    root = win32gui.GetAncestor(hwnd, win32con.GA_ROOT)
    if not root or not win32gui.IsWindow(root):
        raise RuntimeError("Recording window lost its host")
    parent = win32gui.GetAncestor(hwnd, win32con.GA_PARENT) if hwnd != root else None
    if win32gui.IsIconic(hwnd) or (root != hwnd and win32gui.IsIconic(root)):
        raise RuntimeError("Recording window minimized")
    if _is_hung(hwnd):
        raise RuntimeError("Recording window is unresponsive")
    thread, pid = win32process.GetWindowThreadProcessId(hwnd)
    identity = (thread, pid, psutil.Process(pid).create_time(), win32gui.GetClassName(hwnd),
                root, parent)
    x, y, right, bottom = win32gui.GetClientRect(hwnd)
    return identity, (right - x, bottom - y)


def _window_image(hwnd):
    # Never fall back to a desktop crop that could expose an overlapping window.
    image = ImageGrab.grab(window=hwnd)
    if not image.getbbox():
        raise RuntimeError("Window capture returned a black frame")
    return image


def _validate_size(width, height):
    if min(width, height) < 1 or width * height > 32_000_000 or max(width, height) > 32767:
        raise ValueError("Unsupported recording dimensions")


class ScreenSource:
    """Open, read and close on the same recording thread. Coordinates are physical pixels."""

    def __init__(self, *, hwnd: int | None = None, region: tuple[int, int, int, int] | None = None,
                 max_width: int = 1920, max_height: int = 1080):
        if hwnd is not None and region is not None:
            raise ValueError("Select either hwnd or region")
        if hwnd is not None and (type(hwnd) is not int or not 0 < hwnd <= 0xFFFFFFFF):
            raise ValueError("Invalid window handle")
        if region is not None:
            if (not isinstance(region, (tuple, list)) or len(region) != 4
                    or not all(type(n) is int for n in region)):
                raise ValueError("region must contain integer left, top, width and height")
            _validate_size(*region[2:])
        if any(type(n) is not int or not 1 <= n <= 32767 for n in (max_width, max_height)):
            raise ValueError("Invalid maximum recording dimensions")
        self._hwnd = hwnd
        self._region = tuple(region) if region is not None else None
        self._bounds = max_width, max_height
        self._resources = None
        self._reader = None

    def _state(self):
        native.require_input()
        if self._hwnd is not None:
            return _window_state(self._hwnd)
        geometry = native.geometry()
        return geometry, (self._region or geometry)[2:]

    def __enter__(self):
        if self._resources is not None:
            raise RuntimeError("Recording source already open")
        with ExitStack() as resources:
            resources.enter_context(native.physical_pixels())
            self._initial = self._state()
            self._image_size = None
            identity, size = self._initial
            _validate_size(*size)
            if self._hwnd is None:
                x, y, width, height = identity
                area = self._region or identity
                left, top, rw, rh = area
                if left < x or top < y or left + rw > x + width or top + rh > y + height:
                    raise ValueError("Recording region lies outside the virtual desktop")
                self._reader = resources.enter_context(_desktop_reader(area))
            else:
                self._reader = lambda: _window_image(self._hwnd)
            self._thread = threading.get_ident()
            self._resources = resources.pop_all()
        return self

    def _check_thread(self):
        if self._resources is None or self._thread != threading.get_ident():
            raise RuntimeError("Recording source is closed or running on a different thread")

    def grab(self) -> Image.Image:
        self._check_thread()
        if self._state() != self._initial:
            raise RuntimeError("Recording target changed")
        image = self._reader()
        # PrintWindow may return logical pixels for a DPI-virtualized process.
        # Validate the client geometry and the returned bitmap independently.
        if self._image_size is None:
            _validate_size(*image.size)
            self._image_size = image.size if self._hwnd is not None else self._initial[1]
        if self._state() != self._initial or image.size != self._image_size:
            raise RuntimeError("Recording target changed during capture")
        if image.mode != "RGB":
            image = image.convert("RGB")
        image.thumbnail(self._bounds, Image.Resampling.BILINEAR)
        return image

    def __exit__(self, *exc):
        self._check_thread()
        resources, self._resources, self._reader = self._resources, None, None
        resources.close()
