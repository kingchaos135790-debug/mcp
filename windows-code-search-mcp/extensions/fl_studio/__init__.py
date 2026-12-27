"""Expose FL Studio tools on the Windows node and standalone server."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastmcp import FastMCP

    from server_runtime import ServerContext

    from .bridge import FLStudioBridge


class FLStudioExtension:
    def __init__(self, bridge: FLStudioBridge | None = None):
        self.bridge = bridge

    def register(self, mcp: FastMCP, context: ServerContext) -> None:
        from .bridge import FLStudioBridge
        from .registry import FLToolRegistry
        from .tools.arrangement import register_arrangement_tools
        from .tools.channels import register_channel_tools
        from .tools.mixer import register_mixer_tools
        from .tools.piano_roll import register_piano_roll_tools
        from .tools.plugins import register_plugin_tools
        from .tools.transport import register_transport_tools

        from .tools.catalog import register_catalog_tools
        from .tools.media import register_media_tools
        from .tools.project import register_project_tools
        from .tools.window import register_window_tools

        bridge = self.bridge or FLStudioBridge()
        tools = FLToolRegistry(mcp)

        @tools.tool()
        def fl_connection_status() -> dict:
            """Check installed scripts, MIDI ports and a live reply from FL Studio on this PC."""
            return bridge.status()

        @tools.tool()
        def fl_connect() -> str:
            """Rediscover the dedicated loopMIDI port and check that FL Studio responds."""
            status = bridge.status()
            if not status["connected"]:
                raise RuntimeError(status["error"])
            return f"FL Studio replied on {status['port_name']}."

        register_transport_tools(tools, bridge)
        register_channel_tools(tools, bridge)
        register_mixer_tools(tools, bridge)
        register_plugin_tools(tools, bridge)
        register_arrangement_tools(tools, bridge)
        register_piano_roll_tools(tools, bridge)
        media_tools = FLToolRegistry(mcp)
        register_media_tools(media_tools)
        register_catalog_tools(media_tools, bridge.hardware.parents[2])
        register_project_tools(tools, bridge)
        register_window_tools(tools, bridge)

    async def start(self, context: ServerContext) -> None:
        pass

    async def stop(self, context: ServerContext) -> None:
        pass
