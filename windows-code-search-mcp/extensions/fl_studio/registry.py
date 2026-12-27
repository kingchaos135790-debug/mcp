"""Keep upstream tool signatures while serializing access to FL's shared files."""

from __future__ import annotations

from functools import wraps
from threading import Lock

from fastmcp import FastMCP
from mcp.types import ToolAnnotations

# FastMCP runs synchronous tools in worker threads. The FL controller and Piano
# roll each expose a single request/response pair shared by every MCP session.
_FL_LOCK = Lock()


class FLToolRegistry:
    def __init__(self, mcp: FastMCP):
        self.mcp = mcp

    def tool(self):
        def register(fn):
            readonly = fn.__name__.startswith(("fl_get_", "fl_is_")) or fn.__name__ in {
                "fl_connection_status", "fl_connect",
            }

            @wraps(fn)
            def serialized(*args, **kwargs):
                with _FL_LOCK:
                    return fn(*args, **kwargs)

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
