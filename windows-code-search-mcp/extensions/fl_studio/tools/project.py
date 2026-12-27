"""Project operations exposed through the FL controller."""


def register_project_tools(tools,bridge):
    @tools.tool()
    def fl_get_project_info() -> dict:
        """Inspect project title, tempo, selected pattern, UI focus and unsaved changes."""
        return bridge.send_command("project.inspect")

    @tools.tool()
    def fl_set_tempo(bpm: float) -> dict:
        """Set project tempo in BPM, then read it back."""
        return bridge.send_command("project.tempo",{"bpm":bpm})

    @tools.tool()
    def fl_select_pattern(pattern: int) -> dict:
        """Select an existing pattern. In the playlist, use guarded UI clicks to place clips."""
        return bridge.send_command("project.selectPattern",{"pattern":pattern})

    @tools.tool()
    def fl_add_arrangement_markers(markers: list[dict]) -> dict:
        """Add named arrangement markers at absolute FL ticks. Each marker has ticks and name."""
        return bridge.send_command("project.markers",{"markers":markers})

    @tools.tool()
    def fl_focus_instrument(channel: int) -> dict:
        """Select an existing channel and open its instrument or sampler editor."""
        return bridge.send_command("project.focusChannel",{"channel":channel})

    @tools.tool()
    def fl_focus_effect(track: int, slot: int) -> dict:
        """Open an existing mixer effect's editor using a zero-based slot index."""
        return bridge.send_command("project.focusEffect",{"track":track,"slot":slot})

    @tools.tool()
    def fl_open_plugin_picker(kind: str = "instrument", track: int = 0) -> dict:
        """Open instrument or effect picker (selected mixer track for effects); inspect UI before selecting."""
        return bridge.send_command("project.picker",{"kind":kind,"track":track})

    @tools.tool()
    def fl_get_mixer_peaks(track: int = 0) -> dict:
        """Read current left/right peak meters for a mixer track."""
        return bridge.send_command("project.peaks",{"track":track})
