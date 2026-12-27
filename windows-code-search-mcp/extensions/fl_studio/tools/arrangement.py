"""Pattern and playlist track tools for FL Studio."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..bridge import FLStudioBridge
    from ..registry import FLToolRegistry


def register_arrangement_tools(tools: FLToolRegistry, bridge: FLStudioBridge) -> None:
    """Register pattern and playlist track tools with the MCP server."""

    def call(action: str, **params) -> dict:
        return bridge.send_command(action, params)

    @tools.tool()
    def fl_get_patterns() -> dict:
        """List all patterns with their name and color (hex)."""
        return call("patterns.getAll")

    @tools.tool()
    def fl_set_pattern(pattern: int, name: str, red: int, green: int, blue: int) -> dict:
        """Set the name and color of a pattern.

        Args:
            pattern: Pattern number (1-based)
            name: New name for the pattern
            red: Red component (0-255)
            green: Green component (0-255)
            blue: Blue component (0-255)
        """
        return call("patterns.set", index=pattern, name=name, r=red, g=green, b=blue)

    @tools.tool()
    def fl_get_playlist_tracks() -> dict:
        """List playlist tracks that have a custom name, with name and color (hex)."""
        return call("playlist.getTracks")

    @tools.tool()
    def fl_set_playlist_track(track: int, name: str, red: int, green: int, blue: int) -> dict:
        """Set the name and color of a playlist track.

        Args:
            track: Playlist track number (1-based)
            name: New name for the track
            red: Red component (0-255)
            green: Green component (0-255)
            blue: Blue component (0-255)
        """
        return call("playlist.setTrack", index=track, name=name, r=red, g=green, b=blue)
