"""Keep upstream tool signatures while serializing access to FL's shared files."""

from __future__ import annotations

import asyncio
from functools import wraps

from fastmcp import FastMCP
from mcp.types import ToolAnnotations

from .locking import Dispatch, QUEUE_TIMEOUT


class FLToolRegistry:
    def __init__(self, mcp: FastMCP):
        self.mcp = mcp
        self._queue = asyncio.Lock()

    def _finished(self, worker):
        self._queue.release()
        # The caller may have gone away before the worker raised.
        if not worker.cancelled():
            worker.exception()

    async def _run(self, fn, args, kwargs):
        dispatch = Dispatch()
        # Wait outside the thread pool. Cancelled waiters never start a worker.
        try:
            async with asyncio.timeout(QUEUE_TIMEOUT):
                await self._queue.acquire()
        except TimeoutError as exc:
            raise TimeoutError("FL request expired in the local queue before dispatch.") from exc
        worker = asyncio.create_task(asyncio.to_thread(dispatch.invoke, fn, args, kwargs))
        # Retain the slot until any in-flight MIDI exchange actually finishes.
        worker.add_done_callback(self._finished)
        try:
            return await asyncio.shield(worker)
        except asyncio.CancelledError:
            dispatch.cancelled.set()
            raise

    def tool(self):
        def register(fn):
            readonly = fn.__name__.startswith(("fl_get_", "fl_is_")) or fn.__name__ in {
                "fl_connection_status", "fl_connect",
            }

            @wraps(fn)
            async def serialized(*args, **kwargs):
                return await self._run(fn, args, kwargs)

            self.mcp.tool(
                name=fn.__name__,
                tags={"fl_studio"},
                annotations=ToolAnnotations(
                    readOnlyHint=readonly,
                    destructiveHint=not readonly,
                    idempotentHint=readonly,
                    openWorldHint=False,
                ),
            )(serialized)
            return fn

        return register
