"""Short-lived screenshot coordinates and guarded physical clicks."""
from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
import time
from uuid import uuid4

from PIL import Image, ImageChops, ImageGrab, ImageStat

from . import native

CAPTURE_TTL = 90
MAX_FRAMES = 2


@dataclass
class Frame:
    geometry: tuple[int, int, int, int]
    foreground: tuple[int, int]
    original: Image.Image
    rendered: tuple[int, int]
    expires: float
    focus: tuple[int, int] | None = None

    def point(self, x: int, y: int) -> tuple[int, int]:
        left, top, width, height = self.geometry
        rw, rh = self.rendered
        if type(x) is not int or type(y) is not int or not (0 <= x < rw and 0 <= y < rh):
            raise ValueError(f"Coordinates must be within the {rw}x{rh} screenshot")
        # Pixel-centre mapping, including negative monitor origins.
        return left + ((2*x+1)*width)//(2*rw), top + ((2*y+1)*height)//(2*rh)


def _screen():
    native.require_input()
    geometry = native.geometry()
    if min(geometry[2:]) <= 0 or geometry[2]*geometry[3] > 32_000_000:
        raise RuntimeError("Unsupported virtual desktop dimensions")
    foreground = native.foreground()
    image = ImageGrab.grab(all_screens=True).convert("RGB")
    if (image.size != geometry[2:] or native.geometry() != geometry
            or native.foreground() != foreground):
        raise RuntimeError("Desktop geometry or foreground changed during capture; retry")
    native.require_input()
    return geometry, foreground, image


def capture(max_width: int, max_height: int):
    if not 320 <= max_width <= 4096 or not 240 <= max_height <= 4096:
        raise ValueError("max_width must be 320-4096; max_height must be 240-4096")
    with native.physical_pixels():
        try:
            focus = native.keyboard_focus()
        except RuntimeError:
            focus = None
        geometry, foreground, original = _screen()
        if focus is not None and native.keyboard_focus() != focus:
            raise RuntimeError("Keyboard focus changed during capture; retry")
    image = original.copy()
    image.thumbnail((max_width, max_height), Image.Resampling.LANCZOS)
    output = BytesIO()
    image.save(output, format="PNG")
    return Frame(geometry, foreground, original, image.size, time.monotonic()+CAPTURE_TTL, focus), output.getvalue()


def _verify_near_point(frame, fresh, x, y):
    px, py = x-frame.geometry[0], y-frame.geometry[1]
    width, height = fresh.size
    region = (max(0, px-12), max(0, py-12), min(width, px+13), min(height, py+13))
    diff = ImageChops.difference(frame.original.crop(region), fresh.crop(region))
    if max(ImageStat.Stat(diff).mean) > 2:
        raise RuntimeError("Screen content near the click changed; capture again")


class ScreenSession:
    def __init__(self):
        self.frames: dict[str, Frame] = {}

    def save(self, frame):
        now = time.monotonic()
        self.frames = {k: v for k, v in self.frames.items() if v.expires > now}
        while len(self.frames) >= MAX_FRAMES:
            self.frames.pop(next(iter(self.frames)))
        key = uuid4().hex
        self.frames[key] = frame
        return {"capture_id": key, "width": frame.rendered[0], "height": frame.rendered[1],
                "origin_x": frame.geometry[0], "origin_y": frame.geometry[1],
                "physical_width": frame.geometry[2], "physical_height": frame.geometry[3],
                "foreground_hwnd": frame.foreground[0], "expires_in_seconds": CAPTURE_TTL,
                "coordinates": "Image pixels, top-left origin; one Click or RunSteps call per capture."}

    def consume(self, capture_id):
        frame = self.frames.pop(capture_id, None)
        if frame is None or frame.expires <= time.monotonic():
            raise ValueError("Screenshot ID is missing, used or expired; capture again")
        return frame

    def click(self, capture_id, x, y, button, clicks):
        return self.click_frame(self.consume(capture_id), x, y, button, clicks)

    def click_frame(self, frame, x, y, button, clicks, check=lambda: None, foreground_only=False):
        check()
        if time.monotonic() >= frame.expires:
            raise ValueError("Screenshot expired; capture again")
        point = frame.point(x, y)
        with native.physical_pixels():
            geometry, foreground, image = _screen()
            if geometry != frame.geometry or foreground != frame.foreground:
                raise RuntimeError("Desktop geometry or foreground changed; capture again")
            _verify_near_point(frame, image, *point)
            target = native.point_target(*point)

            if foreground_only and target != frame.foreground:
                raise RuntimeError("Batch click target is not the captured foreground window; inspect a new screenshot")

            def verify():
                check()
                if (native.geometry() != frame.geometry or native.foreground() != frame.foreground
                        or native.point_target(*point) != target):
                    raise RuntimeError("Desktop or target changed before clicking; capture again")

            sent = native.click(*point, button, clicks, verify)
        return {"input_accepted": True, "events_sent": sent, "screen_x": point[0],
                "screen_y": point[1], "target_hwnd": target[0],
                "verify_with_new_screenshot": True}
