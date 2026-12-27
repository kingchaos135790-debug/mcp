"""Keep integration tools private until the caller selects a toolset and member."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from dataclasses import dataclass
import re
from typing import TYPE_CHECKING, Any

from anyio import CancelScope
from fastmcp import Context, FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools.tool import Tool, ToolResult
from mcp.types import ToolAnnotations

if TYPE_CHECKING:
    from server_extensions import ServerExtension
    from server_runtime import ServerContext


# Stateless HTTP can outlive the caller's connection. Keep the cancellation
# scope local to the active integration call on this node's event loop.
_ACTIVE_CALLS: dict[tuple[asyncio.AbstractEventLoop, str], CancelScope] = {}


def cancel_toolset_request(token: str) -> bool:
    scope = _ACTIVE_CALLS.get((asyncio.get_running_loop(), token))
    if scope is None:
        return False
    scope.cancel()
    return True


@dataclass(frozen=True)
class Toolset:
    name: str
    description: str
    extension: ServerExtension


def _summary(tool: Tool) -> dict:
    description = (tool.description or "").strip().split("\n", 1)[0]
    return {
        "tool_name": tool.name,
        "description": description[:160],
        "required": tool.parameters.get("required", []),
        "read_only": bool(tool.annotations and tool.annotations.readOnlyHint),
    }


def _page(items: list[dict], key: str, offset: int, limit: int) -> dict:
    if offset < 0 or not 1 <= limit <= 25:
        raise ToolError("Use a nonnegative offset and a limit from 1 to 25.")
    end = offset + limit
    return {
        key: items[offset:end],
        "total": len(items),
        "next_offset": end if end < len(items) else None,
    }


class ToolsetsExtension:
    """Each member runs on its own integration's unmounted FastMCP instance."""

    def __init__(self, *groups: Toolset):
        self.groups = {}
        self._lifecycle = AsyncExitStack()
        for group in groups:
            if not re.fullmatch(r"[a-z][a-z0-9_]*", group.name):
                raise ValueError(f"Invalid toolset name: {group.name}")
            if group.name in self.groups:
                raise ValueError(f"Duplicate toolset: {group.name}")
            self.groups[group.name] = group

    def register(self, mcp: FastMCP, context: ServerContext) -> None:
        # Do not mount the children or resolve user input on the parent server.
        servers = {}
        for group in self.groups.values():
            private = FastMCP(name=group.name)
            group.extension.register(private, context)
            servers[group.name] = private

        def resolve(toolset: str) -> FastMCP:
            if toolset not in servers:
                raise ToolError(f"Unknown toolset {toolset!r}. Call get_toolset with no arguments.")
            return servers[toolset]

        # Only integrations with a dispatcher hook receive a resolver. Ordinary
        # members remain private and can never fall through to a core tool.
        for group in self.groups.values():
            binder = getattr(group.extension, "bind_tool_resolver", None)
            if binder is not None:
                binder(lambda name: resolve(name) if name else mcp)

        @mcp.tool(annotations=ToolAnnotations(
            readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False,
        ))
        async def get_toolset(
            toolset: str = "",
            tool_name: str = "",
            query: str = "",
            offset: int = 0,
            limit: int = 20,
            members: list[str] | None = None,
        ) -> dict:
            """Discover integrations such as FL Studio. Omit arguments to list toolsets.

            Pass toolset to browse tools, optionally filtering by query. Follow next_offset
            for more results. Add tool_name for the full input schema, output schema and
            safety annotations. Use call_toolset_tool to run a member. The optional members
            filter limits results to exact toolset.tool_name pairs.
            """
            if tool_name and not toolset:
                raise ToolError("Specify the toolset when looking up a tool_name.")
            if tool_name and query:
                raise ToolError("Use either an exact tool_name or a search query.")
            permitted = set(members) if members is not None else None
            term = query.strip().casefold()

            async def visible(name: str) -> list[Tool]:
                tools = await resolve(name).list_tools()
                return sorted(
                    (tool for tool in tools if permitted is None or f"{name}.{tool.name}" in permitted),
                    key=lambda tool: tool.name,
                )

            if not toolset:
                groups = []
                for name, group in sorted(self.groups.items()):
                    if term not in f"{name} {group.description}".casefold():
                        continue
                    tools = await visible(name)
                    if tools:
                        groups.append({
                            "toolset": name, "description": group.description, "tool_count": len(tools),
                        })
                return _page(groups, "toolsets", offset, limit)

            tools = await visible(toolset)
            if tool_name:
                tool = next((item for item in tools if item.name == tool_name), None)
                if tool is None:
                    raise ToolError(f"Unknown or unavailable tool {tool_name!r} in {toolset!r}.")
                schema = tool.to_mcp_tool().model_dump(mode="json", by_alias=True, exclude_none=True)
                return {"toolset": toolset, "tool_name": tool_name, **schema}

            items = [
                _summary(tool) for tool in tools
                if term in f"{tool.name} {tool.description or ''}".casefold()
            ]
            return {"toolset": toolset, **_page(items, "tools", offset, limit)}

        @mcp.tool(output_schema=None, annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True,
        ))
        async def call_toolset_tool(
            toolset: str, tool_name: str, arguments: dict[str, Any] | None = None,
            ctx: Context = None,
        ) -> ToolResult:
            """Run a tool found via get_toolset. Pass its exact toolset, tool_name and JSON arguments.

            Omit arguments for tools with no inputs. The selected tool may modify state.
            Use device_id only at the top level when routing through a gateway.
            """
            server = resolve(toolset)
            if arguments and "device_id" in arguments:
                raise ToolError("Pass device_id outside arguments on the gateway.")
            if await server.get_tool(tool_name) is None:
                raise ToolError(f"Unknown or unavailable tool {tool_name!r} in {toolset!r}.")
            request = getattr(ctx, "request_context", None)
            meta = dict(getattr(request, "meta", None) or {})
            token = meta.get("windows-mcp/toolset-cancel-token")
            if not isinstance(token, str) or not re.fullmatch(r"toolset-[0-9a-f]{32}", token):
                return await server.call_tool(tool_name, arguments or {})

            key = (asyncio.get_running_loop(), token)
            if key in _ACTIVE_CALLS:
                raise ToolError("Duplicate toolset cancellation token")
            with CancelScope() as scope:
                _ACTIVE_CALLS[key] = scope
                try:
                    return await server.call_tool(tool_name, arguments or {})
                finally:
                    del _ACTIVE_CALLS[key]
            raise ToolError("Toolset call cancelled")

    async def start(self, context: ServerContext) -> None:
        for group in self.groups.values():
            self._lifecycle.push_async_callback(group.extension.stop, context)
            await group.extension.start(context)

    async def stop(self, context: ServerContext) -> None:
        await self._lifecycle.aclose()
