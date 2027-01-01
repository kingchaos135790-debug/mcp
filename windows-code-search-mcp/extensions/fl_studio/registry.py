"""Keep upstream tool signatures while serializing access to FL's shared files."""

from __future__ import annotations

import asyncio
from functools import wraps
from inspect import signature

from fastmcp import FastMCP
from mcp.types import ToolAnnotations

from .locking import Dispatch, QUEUE_TIMEOUT


class FLToolRegistry:
    def __init__(self, mcp: FastMCP, *, startup=None):
        self.mcp = mcp
        self.startup = startup
        self._preparing = asyncio.Lock()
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

    async def _prepare(self):
        # Startup has its own budget. Do not spend the edit's three seconds
        # waiting for Windows, or occupy a thread per simultaneous caller.
        from .startup import STARTUP_TIMEOUT

        async with asyncio.timeout(STARTUP_TIMEOUT + 1):
            async with self._preparing:
                dispatch = Dispatch()
                try:
                    await asyncio.to_thread(dispatch.invoke, self.startup.ensure, (), {})
                except asyncio.CancelledError:
                    dispatch.cancelled.set()
                    raise

    def tool(self, *, live=True):
        def register(fn):
            readonly = fn.__name__.startswith(("fl_get_", "fl_is_")) or fn.__name__ in {
                "fl_connection_status", "fl_connect", "fl_validate_alignment",
            }

            starts_apps = live and self.startup is not None
            params = signature(fn)

            @wraps(fn)
            async def serialized(*args, **kwargs):
                if starts_apps:
                    inputs = params.bind(*args, **kwargs).arguments
                    if inputs.get("auto_trigger", True) and inputs.get("auto_start", True):
                        try:
                            await self._prepare()
                        except (RuntimeError, OSError, ValueError) as exc:
                            if fn.__name__ != "fl_connection_status":
                                raise
                            return self.startup.bridge.connection_info(str(exc) or "FL startup timed out.")
                return await self._run(fn, args, kwargs)

            if starts_apps:
                serialized.__doc__ = (fn.__doc__ or "").rstrip() + (
                    "\n\nStarts loopMIDI and FL Studio on demand for live control."
                )

            self.mcp.tool(
                name=fn.__name__,
                tags={"fl_studio"},
                annotations=ToolAnnotations(
                    readOnlyHint=readonly and not starts_apps,
                    destructiveHint=not readonly,
                    idempotentHint=readonly,
                    openWorldHint=False,
                ),
            )(serialized)
            return fn

        return register
