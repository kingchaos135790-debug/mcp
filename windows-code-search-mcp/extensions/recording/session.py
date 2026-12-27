"""One time-limited, silent screen capture. No input, microphone or external processes."""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
import io
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
import time
from uuid import uuid4

from .avi import AviWriter

SECOND = 1_000_000_000
MAX_VIDEO_BYTES = 1024**3
RESERVE_BYTES = 256 * 1024**2


def output_root():
    configured = os.environ.get("MCP_RECORDING_DIR")
    if configured:
        path = Path(configured)
    elif Path("E:/").is_dir():
        path = Path("E:/Recordings/Windows-MCP")
    else:
        path = Path.home() / "Videos" / "Windows-MCP"
    if not path.is_absolute() or path.drive.startswith("\\\\"):
        raise ValueError("MCP_RECORDING_DIR must be an absolute local directory")
    root = path.resolve()
    if root.drive.startswith("\\\\"):
        raise ValueError("Use a local recording directory")
    root.mkdir(parents=True, exist_ok=True)
    return root


def check_space(directory, jpeg, count):
    # Leave room for the next JPEG and for finalizing the index and timeline.
    needed = len(jpeg) + 4096 + (count + 1) * 192
    if shutil.disk_usage(directory).free < RESERVE_BYTES + needed:
        raise OverflowError("Insufficient free space for video and frame timestamps")


def screen_source(**kwargs):
    from .source import ScreenSource
    return ScreenSource(**kwargs)


@dataclass(frozen=True)
class Stamp:
    start_ns: int
    end_ns: int
    source_frame: int

    def row(self, index):
        return {"index": index, "start_ns": self.start_ns, "end_ns": self.end_ns,
                "source_frame": self.source_frame}


def write_timeline(path, stamps, fps):
    with path.open("x", encoding="utf-8") as fh:
        json.dump({"clock": "perf_counter_ns", "fps": fps,
                   "frames": [s.row(i) for i, s in enumerate(stamps)]},
                  fh, separators=(",", ":"))


class Recording:
    def __init__(self, owner, root, fps, seconds, options, source_factory=screen_source):
        self.owner = owner
        self.id = uuid4().hex
        self.path = root / (self.id + ".avi")
        self.timeline = self.path.with_suffix(".json")
        self.options = options
        self.fps = fps
        self.seconds = seconds
        self.factory = source_factory
        self.ready = Event()
        self.stop = Event()
        self.stop_ns = None
        self.finished = Event()
        self.thread = Thread(target=self._worker, name="MCP-screen-capture", daemon=True)
        self.stamps = []
        self.unique = 0
        self.size = None
        self.latest = None
        self._lock = Lock()
        self.reason = None
        self.error = None
        self.finalized = False
        self.timeline_saved = False
        self.ended_at = None
        self.deadline_ns = 0

    def request_stop(self):
        with self._lock:
            if self.stop_ns is None:
                self.stop_ns = time.perf_counter_ns()
            self.stop.set()

    def is_active(self):
        return bool(self.ready.is_set() and not self.stop.is_set() and not self.finished.is_set()
                    and self.reason is None and time.perf_counter_ns() < self.deadline_ns)

    def status(self):
        with self._lock:
            count = len(self.stamps)
            first = self.stamps[0].start_ns if count else None
            last = self.stamps[-1].end_ns if count else None
            unique = self.unique
        if self.finished.is_set():
            state = "failed" if self.error else "stopped"
        elif self.stop.is_set():
            state = "stopping"
        else:
            state = "recording" if count else "starting"
        return {
            "recording_id": self.id, "status": state, "clock": "perf_counter_ns",
            "fps": self.fps, "max_seconds": self.seconds, "size": self.size, "audio": False,
            "frames": count, "captured_frames": unique, "repeated_frames": count - unique,
            "first_start_ns": first, "last_end_ns": last,
            "duration_seconds": round(count / self.fps, 4),
            "reason": self.reason, "error": self.error,
            "path": str(self.path) if self.finalized else None,
            "timeline": str(self.timeline) if self.timeline_saved else None,
        }

    def peek(self):
        with self._lock:
            if not self.latest:
                raise RuntimeError("No captured frame")
            return self.stamps[-1].row(len(self.stamps)-1), self.latest

    def _append(self, out, jpeg, stamp):
        if out.size + len(jpeg) + 32 * (out.count + 1) > MAX_VIDEO_BYTES:
            raise OverflowError("Recording reached its 1 GiB file limit")
        check_space(self.path.parent, jpeg, out.count)
        out.write(jpeg)
        with self._lock:
            if stamp.source_frame == len(self.stamps):
                self.unique += 1
            self.stamps.append(stamp)
            self.latest = jpeg
        self.ready.set()

    def _capture(self, source, stack, pending):
        out = None
        origin = time.perf_counter_ns()
        limit = self.fps * self.seconds
        while not self.stop.is_set():
            index = len(self.stamps)
            if index >= limit:
                remaining = origin + self.seconds * SECOND - time.perf_counter_ns()
                self.stop.wait(max(0, remaining) / SECOND)
                break
            due = origin + index * SECOND // self.fps
            if self.stop.wait(max(0, due - time.perf_counter_ns()) / SECOND):
                break
            start = time.perf_counter_ns()
            if out is not None and start >= origin + self.seconds * SECOND:
                break
            image = source.grab()
            end = time.perf_counter_ns()
            if self.stop.is_set():
                break
            if out is None:
                origin = start
                self.deadline_ns = origin + self.seconds * SECOND
                self.size = image.size
                out = stack.enter_context(AviWriter(pending, *self.size, self.fps))
            if image.size != self.size:
                raise RuntimeError("Frame dimensions changed")
            buf = io.BytesIO()
            image.save(buf, format="JPEG", quality=88)
            if not self.stamps and time.perf_counter_ns() >= self.deadline_ns:
                raise TimeoutError("Recording expired while preparing its first frame")
            # Keep a constant playback rate. Missing slots repeat the last sample,
            # with its real capture interval kept in the sidecar.
            slot = min(limit - 1, ((start - origin)*self.fps + SECOND//2)//SECOND)
            while len(self.stamps) < slot:
                self._append(out, self.latest, self.stamps[-1])
            self._append(out, buf.getvalue(), Stamp(start, end, len(self.stamps)))
        # If the last read was slow or interrupted, no subsequent read will
        # backfill its skipped slots. Preserve elapsed time up to the stop request.
        if out is not None:
            cutoff = self.stop_ns if self.stop_ns is not None else origin + self.seconds * SECOND
            expected = min(limit, ((cutoff-origin)*self.fps + SECOND-1)//SECOND)
            while len(self.stamps) < expected:
                self._append(out, self.latest, self.stamps[-1])
        self.reason = "stop_requested" if self.stop.is_set() else "duration_limit"

    def _worker(self):
        try:
            if shutil.disk_usage(self.path.parent).free < RESERVE_BYTES:
                raise OSError("Insufficient disk space for recording")
            # Never expose a live or empty AVI at the published path. Rename
            # on the same Windows volume after closing each file, without replace.
            with TemporaryDirectory(dir=self.path.parent, prefix=".recording-") as tmp:
                pending = Path(tmp) / "recording.avi"
                with ExitStack() as stack:
                    try:
                        source = stack.enter_context(self.factory(**self.options))
                        self._capture(source, stack, pending)
                    except OverflowError as exc:
                        self.reason = "size_limit"
                        self.error = str(exc)
                    except Exception as exc:
                        self.reason = "capture_error"
                        self.error = str(exc)[:400] or type(exc).__name__
                if self.stamps:
                    pending.rename(self.path)
                    self.finalized = True
                    metadata = pending.with_suffix(".json")
                    write_timeline(metadata, self.stamps, self.fps)
                    metadata.rename(self.timeline)
                    self.timeline_saved = True
        except Exception as exc:
            self.error = str(exc)[:400] or type(exc).__name__
            self.reason = "output_error"
        finally:
            self.ended_at = time.monotonic()
            self.finished.set()
            self.ready.set()
