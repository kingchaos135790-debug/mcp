"""Screen input and vision as a private toolset, without top-level tool growth."""
from __future__ import annotations

import asyncio
import base64
import json
from threading import Event
from typing import Annotated, Literal

from fastmcp import FastMCP
from fastmcp.tools.tool import ToolResult
from mcp.types import ImageContent, TextContent, ToolAnnotations
from pydantic import Field

from . import native
from .batch import MAX_STEPS, Step, run_steps
from .gate import desktop_gate
from .session import ScreenSession, capture


def image_result(meta, png=None):
    content = [TextContent(type="text", text=json.dumps(meta))]
    if png is not None:
        content.append(ImageContent(type="image", data=base64.b64encode(png).decode("ascii"),
                                    mimeType="image/png"))
    return ToolResult(content=content, structured_content=meta)


async def dispatch(fn):
    cancelled = Event()

    def run():
        with desktop_gate(cancelled):
            return fn(cancelled)

    worker = asyncio.create_task(asyncio.to_thread(run))

    def finish(task):
        if not task.cancelled():
            task.exception()

    worker.add_done_callback(finish)
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        # The worker retains the gate until in-flight input is done and observes
        # cancellation before the next input. Never run two batches concurrently.
        cancelled.set()
        raise


class ComputerUseExtension:
    def register(self, mcp: FastMCP, context) -> None:
        screen = ScreenSession()

        @mcp.tool(annotations=ToolAnnotations(
            readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False,
        ))
        async def InputStatus() -> dict:
            """Diagnose ordinary desktop availability before screen input; does not move or click."""
            return native.input_status()

        @mcp.tool(output_schema=None, annotations=ToolAnnotations(
            readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False,
        ))
        async def Screenshot(max_width: int = 1600, max_height: int = 1200) -> ToolResult:
            """Capture the visible desktop as a PNG and return an ID for image-pixel input.

            Captures all monitors; covered/minimized window contents are not revealed.
            """
            def take(_):
                frame, png = capture(max_width, max_height)
                return screen.save(frame), png
            meta, png = await dispatch(take)
            return image_result(meta, png)

        @mcp.tool(annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True,
        ))
        async def Click(
            capture_id: str, x: int, y: int, button: Literal["left", "right", "middle"] = "left",
            clicks: Literal[1, 2] = 1,
        ) -> dict:
            """Click an image pixel from a recent Screenshot using checked physical Windows input.

            Rejects expired/reused captures, changed foreground/geometry or a changed click area.
            Successful input insertion is not proof of the UI outcome: take a fresh screenshot.
            """
            def click(cancelled):
                frame = screen.consume(capture_id)
                def check():
                    if cancelled.is_set():
                        raise RuntimeError("Desktop request cancelled before input")
                return screen.click_frame(frame, x, y, button, clicks, check=check)
            return await dispatch(click)

        @mcp.tool(output_schema=None, annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True,
        ))
        async def RunSteps(
            capture_id: str,
            steps: Annotated[list[Step], Field(min_length=1, max_length=MAX_STEPS)],
        ) -> ToolResult:
            """Run up to 12 guarded click/type_text/key/wait actions in a captured foreground window.

            Each click must match its original screenshot area; keyboard actions require stable focus.
            Stops on changed foreground, changed click target, cancellation or failure. No automatic retries.
            Use the returned screenshot and per-step results before continuing; new dialogs require inspection.
            """
            result = await dispatch(lambda cancelled: run_steps(screen, capture_id, steps, cancelled))
            return image_result(result.meta, result.png)

    async def start(self, context) -> None:
        return None

    async def stop(self, context) -> None:
        return None
