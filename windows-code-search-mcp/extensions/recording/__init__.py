"""Screen recording is an independent toolset with no scheduler dependency."""
from __future__ import annotations

import asyncio
import base64
import json
from threading import Event
from typing import Annotated, Literal

from fastmcp.exceptions import ToolError
from fastmcp.tools.tool import ToolResult
from mcp.types import ImageContent, TextContent, ToolAnnotations
from pydantic import Field

from .service import Recorder, export_clip, frames

READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
Index = Annotated[int, Field(ge=0, strict=True)]
Positive = Annotated[int, Field(gt=0, strict=True)]
Region = Annotated[list[Annotated[int, Field(strict=True)]], Field(min_length=4, max_length=4)]


class RecordingExtension:
    def __init__(self, recorder=None):
        self.recorder = recorder or Recorder()

    def register(self, mcp, context):
        recorder = self.recorder

        @mcp.tool(annotations=WRITE)
        async def StartRecording(
            source: Literal["window", "region", "desktop"],
            hwnd: Positive | None = None, region: Region | None = None,
            fps: Annotated[int, Field(strict=True, ge=1, le=60)] = 30,
            max_seconds: Annotated[int, Field(strict=True, ge=1, le=300)] = 60,
            max_width: Annotated[int, Field(strict=True, ge=64, le=3840)] = 1920,
            max_height: Annotated[int, Field(strict=True, ge=64, le=2160)] = 1080,
        ) -> dict:
            """Start a silent background video. Returns after the first frame is written.

            Select window with hwnd, region with absolute [left,top,width,height] in physical
            pixels, or desktop for all monitors. Only record a surface the user wants captured.
            Automatically stops at max_seconds or the file limit. FPS is a target.
            """
            if ((source == "window") != (hwnd is not None)
                    or (source == "region") != (region is not None)):
                raise ToolError("Use hwnd only for window and region only for region")
            options = {"hwnd": hwnd, "region": tuple(region) if region else None,
                       "max_width": max_width, "max_height": max_height}
            return await recorder.start(fps, max_seconds, options)

        @mcp.tool(annotations=READ)
        async def GetRecordingStatus(recording_id: str | None = None) -> dict:
            """Get recording state, timing and output paths. Omit ID for this chat's latest recording."""
            return recorder.lookup(recording_id).status()

        @mcp.tool(annotations=WRITE)
        async def StopRecording(recording_id: str) -> dict:
            """Stop a recording by ID and finalize the MJPEG AVI and frame timestamps on this PC."""
            return await recorder.stop(recording_id)

        @mcp.tool(output_schema=None, annotations=READ)
        async def GetFrames(
            recording_id: str, start_frame: Index | None = None, start_ns: Index | None = None,
            count: Annotated[int, Field(strict=True, ge=1, le=6)] = 1,
            stride: Positive = 1,
        ) -> ToolResult:
            """Get the latest live frame or sample up to six frames of a finalized video.

            Supply a zero-based start_frame or a local perf_counter_ns timestamp for the
            first sample starting at or after it. Returned images are for observation only.
            """
            job = recorder.lookup(recording_id)
            items = await asyncio.to_thread(frames, job, start_frame, start_ns, count, stride)
            data = {"recording_id": job.id, "clock": "perf_counter_ns", "frames": [i[0] for i in items]}
            blocks = [TextContent(type="text", text=json.dumps(data))]
            for _, jpeg in items:
                blocks.append(ImageContent(type="image", mimeType="image/jpeg",
                                           data=base64.b64encode(jpeg).decode("ascii")))
            return ToolResult(content=blocks, structured_content=data)

        @mcp.tool(annotations=WRITE)
        async def ExportClip(
            recording_id: str, start_frame: Index | None = None,
            start_ns: Index | None = None, end_frame: Positive | None = None,
        ) -> dict:
            """Export a new clip from a finalized recording without re-encoding. end_frame is exclusive.

            Choose a zero-based start_frame or the first capture starting at/after a local
            perf_counter_ns timestamp such as a sync dispatch_ns. Verify visual onset with GetFrames.
            """
            job = recorder.lookup(recording_id)
            cancelled = Event()
            try:
                return await asyncio.to_thread(export_clip, job, start_frame, start_ns, end_frame, cancelled)
            except asyncio.CancelledError:
                cancelled.set()
                raise

    async def start(self, context):
        self.recorder.closing = False

    async def stop(self, context):
        await self.recorder.shutdown()
