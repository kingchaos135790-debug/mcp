"""Transport control tools for FL Studio."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..bridge import FLStudioBridge
    from ..registry import FLToolRegistry


def register_transport_tools(tools: FLToolRegistry, bridge: FLStudioBridge) -> None:
    """Register transport control tools with the MCP server."""

    @tools.tool()
    def fl_play() -> str:
        """Start or pause FL Studio playback.

        Toggles between play and pause states. If stopped, starts playback.
        If playing, pauses playback.
        """
        result = bridge.send_command("transport.start")

        is_playing = result.get("is_playing", False)
        return f"Playback {'started' if is_playing else 'paused'}"

    @tools.tool()
    def fl_stop() -> str:
        """Stop FL Studio playback completely.

        Stops playback and resets the playback position.
        """
        bridge.send_command("transport.stop")

        return "Playback stopped"

    @tools.tool()
    def fl_record() -> str:
        """Toggle recording mode in FL Studio.

        When enabled, incoming MIDI and audio will be recorded.
        """
        result = bridge.send_command("transport.record")

        is_recording = result.get("is_recording", False)
        return f"Recording {'enabled' if is_recording else 'disabled'}"

    @tools.tool()
    def fl_get_transport_status() -> dict:
        """Get current transport status including playback and recording state.

        Returns information about whether FL Studio is playing, recording,
        the current position, loop mode, and tempo (BPM).
        """
        result = bridge.send_command("transport.getStatus")

        return {
            "is_playing": result.get("is_playing", False),
            "is_recording": result.get("is_recording", False),
            "position": result.get("position", ""),
            "loop_mode": result.get("loop_mode", "pattern"),
            "tempo": result.get("tempo"),
        }

    @tools.tool()
    def fl_set_song_position(position: float, mode: int = 2) -> str:
        """Set the playback position in FL Studio.

        Args:
            position: The position value. Interpretation depends on mode.
            mode: Position format:
                  0 = Percentage (0.0 to 1.0)
                  1 = Time in milliseconds
                  2 = Time in seconds (default)
                  3 = Position in ticks
        """
        if mode not in (0, 1, 2, 3):
            raise ValueError("Use 0 for normalized position, 1 for ms, 2 for seconds or 3 for ticks")
        if position < 0 or (mode == 0 and position > 1):
            raise ValueError("Position must be nonnegative and normalized values cannot exceed 1")
        result = bridge.send_command("transport.setPosition", {
            "position": position,
            "mode": mode,
        })

        new_pos = result.get("position", "")
        return f"Position set to {new_pos}"

    @tools.tool()
    def fl_get_song_length() -> dict:
        """Get the total length of the current song/pattern.

        Returns the length in multiple formats for convenience.
        """
        result = bridge.send_command("transport.getLength")

        return {
            "ticks": result.get("ticks", 0),
            "seconds": result.get("seconds", 0),
            "milliseconds": result.get("milliseconds", 0),
        }

    @tools.tool()
    def fl_set_loop_mode(mode: str) -> str:
        """Set the loop mode between pattern and song.

        Args:
            mode: Either "pattern" or "song"
        """
        if mode not in ("pattern", "song"):
            raise ValueError("mode must be 'pattern' or 'song'")

        bridge.send_command("transport.setLoopMode", {"mode": mode})

        return f"Loop mode set to {mode}"

    @tools.tool()
    def fl_set_playback_speed(speed: float) -> str:
        """Set the playback speed multiplier.

        Args:
            speed: Speed multiplier from 0.25 (quarter speed) to 4.0 (4x speed).
                   1.0 is normal speed.
        """
        if not 0.25 <= speed <= 4.0:
            raise ValueError("Speed must be between 0.25 and 4.0")

        bridge.send_command("transport.setPlaybackSpeed", {"speed": speed})

        return f"Playback speed set to {speed}x"
