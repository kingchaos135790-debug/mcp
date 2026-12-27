"""Session-scoped recorder lifecycle, sample retrieval and frame-index export."""
from __future__ import annotations

import asyncio
from bisect import bisect_left
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from uuid import uuid4

from fastmcp.exceptions import ToolError

from extensions.dispatch_scope import track_background
from session_context import get_current_chat_session_id
from .avi import AviWriter, read_jpeg
from .session import Recording, check_space, output_root, screen_source, write_timeline


def select_frame(job, frame=None, start_ns=None):
    if not job.finished.is_set() or not job.finalized:
        raise ToolError("Stop and finalize the recording before selecting an index")
    if frame is not None and start_ns is not None:
        raise ToolError("Choose either start_frame or start_ns")
    if start_ns is not None:
        frame = bisect_left(job.stamps, start_ns, key=lambda stamp: stamp.start_ns)
    index = 0 if frame is None else frame
    if not 0 <= index < len(job.stamps):
        raise ToolError("No frame at this position or after this timestamp")
    return index


def frames(job, start_frame, start_ns, count, stride):
    if start_frame is None and start_ns is None and count == 1:
        frame = job.peek()
        if len(frame[1]) > 6_000_000:
            raise ToolError("Live frame exceeds 6 MB; reduce recording dimensions")
        return [frame]
    index = select_frame(job, start_frame, start_ns)
    if index + stride*(count-1) >= len(job.stamps):
        raise ToolError("Requested frames exceed the recording")
    items = []
    total = 0
    for i in range(index, index + count*stride, stride):
        image = read_jpeg(job.path, i)
        total += len(image)
        if total > 6_000_000:
            raise ToolError("Request fewer frames per call")
        items.append((job.stamps[i].row(i), image))
    return items


def export_clip(job, start_frame, start_ns, end_frame, cancelled):
    first = select_frame(job, start_frame, start_ns)
    end = end_frame if end_frame is not None else len(job.stamps)
    if not first < end <= len(job.stamps):
        raise ToolError("end_frame is exclusive and must be inside the recording or one past the last frame")
    directory = job.path.parent / f"{job.id}-clip-{uuid4().hex}"
    with TemporaryDirectory(dir=job.path.parent, prefix=".clip-") as tmp:
        stage = Path(tmp) / "export"
        stage.mkdir()
        _write_clip(job, first, end, stage, cancelled)
        if cancelled.is_set():
            raise ToolError("Clip export cancelled")
        # Publish both files in one directory rename after finalization.
        stage.rename(directory)
    return {"path": str(directory / "clip.avi"), "timeline": str(directory / "clip.json"),
            "frames": end-first, "start_frame": first, "end_frame": end,
            "first_start_ns": job.stamps[first].start_ns,
            "offset_from_target_ms": None if start_ns is None else (job.stamps[first].start_ns-start_ns)/1e6}


def _write_clip(job, first, end, stage, cancelled):
    path = stage / "clip.avi"
    timeline = stage / "clip.json"
    stamps = []
    with AviWriter(path, *job.size, job.fps) as output:
        for index in range(first, end):
            if cancelled.is_set():
                raise ToolError("Clip export cancelled")
            jpeg = read_jpeg(job.path, index)
            check_space(path.parent, jpeg, output.count)
            output.write(jpeg)
            stamp = job.stamps[index]
            stamps.append(replace(stamp, source_frame=max(0, stamp.source_frame-first)))
    write_timeline(timeline, stamps, job.fps)


async def _wait(event, timeout):
    async with asyncio.timeout(timeout):
        while not event.is_set():
            await asyncio.sleep(0.01)


class Recorder:
    def __init__(self, factory=screen_source):
        self.factory = factory
        self.jobs = {}
        self.closing = False

    def _expire(self):
        for key, job in list(self.jobs.items()):
            if job.ended_at is not None and time.monotonic() - job.ended_at > 3600:
                del self.jobs[key]

    def lookup(self, recording_id):
        self._expire()
        owner = get_current_chat_session_id()
        if recording_id is None and owner:
            for job in reversed(self.jobs.values()):
                if job.owner == owner:
                    return job
        job = self.jobs.get(recording_id)
        if job is None or job.owner != owner:
            raise ToolError("Unknown or expired recording in this session")
        return job

    async def start(self, fps, seconds, options):
        if self.closing:
            raise ToolError("Recorder shutting down")
        self._expire()
        if any(not job.finished.is_set() for job in self.jobs.values()):
            raise ToolError("Another recording is active on this PC")
        job = Recording(get_current_chat_session_id(), output_root(), fps, seconds, options, self.factory)
        job.thread.start()
        self.jobs[job.id] = job
        while len(self.jobs) > 12:
            del self.jobs[next(iter(self.jobs))]
        try:
            await _wait(job.ready, 10)
            status = job.status()
            if status["status"] != "recording" or not job.is_active():
                raise ToolError(job.error or "Recorder stopped or expired during startup")
            track_background(job.request_stop, job.is_active)
            return status
        except BaseException:
            job.request_stop()
            raise

    async def stop(self, recording_id):
        job = self.lookup(recording_id)
        job.request_stop()
        try:
            await _wait(job.finished, 10)
        except TimeoutError:
            pass
        return job.status()

    async def shutdown(self):
        self.closing = True
        jobs = list(self.jobs.values())
        for job in jobs:
            job.request_stop()
        for job in jobs:
            if not job.finished.is_set():
                try:
                    await _wait(job.finished, 5)
                except TimeoutError:
                    pass
            if job.finished.is_set():
                self.jobs.pop(job.id, None)
