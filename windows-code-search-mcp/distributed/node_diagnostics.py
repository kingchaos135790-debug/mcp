"""Record Python thread stacks if the node event loop stops making progress."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
from datetime import datetime, UTC
import faulthandler
import os
from pathlib import Path


@asynccontextmanager
async def event_loop_diagnostics():
    trace_path = os.getenv("MCP_NODE_WATCHDOG_TRACE_PATH")
    if os.getenv("MCP_ROLE") != "node" or not trace_path:
        yield
        return
    # Separate from the launcher stdout pipe so a blocked pipe cannot hide traces.
    with Path(trace_path).open("a", encoding="utf-8") as stream:
        stream.write(f"{datetime.now(UTC).isoformat()} node pid={os.getpid()} trace armed\n")
        stream.flush()

        def arm():
            faulthandler.dump_traceback_later(25, repeat=True, file=stream)

        async def heartbeat():
            while True:
                await asyncio.sleep(5)
                arm()

        arm()
        task = asyncio.create_task(heartbeat(), name="node-diagnostic-heartbeat")
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            faulthandler.cancel_dump_traceback_later()
