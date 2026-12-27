# name=FL Studio MCP Controller
# url=https://github.com/karl-andres/fl-studio-mcp
# supportedDevices=FLStudioMCP
"""Receive Windows MCP requests on the dedicated loopback MIDI input."""

import json
import os
import time
from pathlib import Path

import channels
import patterns

import fl_mcp_channels
import fl_mcp_plugins
import fl_mcp_session

SCRIPT_DIR = Path.home() / "Documents/Image-Line/FL Studio/Settings/Hardware/FLStudioMCP"
COMMAND_FILE = SCRIPT_DIR / "mcp_command.json"
RESPONSE_FILE = SCRIPT_DIR / "mcp_response.json"


TARGET_FILE = SCRIPT_DIR / "mcp_piano_target.json"
_project = None
_last_target = None


def _sync_target():
    """Publish changes only. The separate Piano roll interpreter cannot query channels."""
    global _last_target
    current = None
    if _project is not None:
        channel = channels.channelNumber(1)
        pattern = patterns.patternNumber()
        if channel >= 0 and pattern > 0:
            current = {
                "pid": os.getpid(), "project": _project, "pattern": pattern,
                "channel": channel, "channel_name": channels.getChannelName(channel, True),
                "pattern_name": patterns.getPatternName(pattern),
            }
    if current != _last_target:
        TARGET_FILE.write_text(json.dumps(current), encoding="utf-8")
        _last_target = current
    return current


def OnProjectLoad(status):
    global _project, _last_target
    _project = str(time.time_ns()) if status == 100 else None
    _last_target = False
    _sync_target()


def OnDeInit():
    OnProjectLoad(0)


def OnIdle():
    _sync_target()


def OnRefresh(flags):
    _sync_target()


def OnInit():
    OnProjectLoad(100)
    print("FL Studio MCP Controller ready", SCRIPT_DIR)


def OnMidiMsg(event):
    if event.midiId == 0x90 and event.data1 == 127 and event.data2 > 0:
        event.handled = True
        execute_pending_command()


def execute_pending_command():
    """Consume once. Ignore late triggers and never dispatch expired edits."""
    try:
        command = json.loads(COMMAND_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return
    except Exception as exc:
        print("FL Studio MCP could not read the request", exc)
        return

    request_id = command.get("id")
    if not request_id or time.time() > command.get("expires", 0):
        return
    try:
        # FL's embedded interpreter allows writes but rejects unlink and rename.
        # Consume before dispatch so repeated MIDI triggers cannot replay edits.
        COMMAND_FILE.write_text("{}", encoding="utf-8")
        result = dispatch_command(command["action"], command["params"])
        response = {"success": True, "id": request_id, **result}
    except Exception as exc:
        response = {"success": False, "id": request_id, "error": str(exc)}
    RESPONSE_FILE.write_text(json.dumps(response), encoding="utf-8")


def dispatch_command(action: str, params: dict) -> dict:
    """Route command to appropriate handler and return result."""

    if action == "piano.getTarget":
        import ui
        if not ui.getFocused(3):  # widPianoRoll
            raise ValueError("Focus the intended Piano roll before editing.")
        return {"target": _sync_target()}

    if action.startswith("project."):
        import fl_mcp_project
        return fl_mcp_project.dispatch(action, params)

    # Transport commands
    if action == "transport.start":
        return fl_mcp_session.handle_transport_start()
    elif action == "transport.stop":
        return fl_mcp_session.handle_transport_stop()
    elif action == "transport.record":
        return fl_mcp_session.handle_transport_record()
    elif action == "transport.getStatus":
        return fl_mcp_session.handle_transport_get_status()
    elif action == "transport.setPosition":
        return fl_mcp_session.handle_transport_set_position(params)
    elif action == "transport.getLength":
        return fl_mcp_session.handle_transport_get_length()
    elif action == "transport.setLoopMode":
        return fl_mcp_session.handle_transport_set_loop_mode(params)
    elif action == "transport.setPlaybackSpeed":
        return fl_mcp_session.handle_transport_set_playback_speed(params)

    # Mixer commands
    elif action == "mixer.getTrackCount":
        return fl_mcp_session.handle_mixer_get_track_count()
    elif action == "mixer.getTrackInfo":
        return fl_mcp_session.handle_mixer_get_track_info(params)
    elif action == "mixer.getAllTracks":
        return fl_mcp_session.handle_mixer_get_all_tracks(params)
    elif action == "mixer.setTrackVolume":
        return fl_mcp_session.handle_mixer_set_track_volume(params)
    elif action == "mixer.setTrackPan":
        return fl_mcp_session.handle_mixer_set_track_pan(params)
    elif action == "mixer.muteTrack":
        return fl_mcp_session.handle_mixer_mute_track(params)
    elif action == "mixer.soloTrack":
        return fl_mcp_session.handle_mixer_solo_track(params)
    elif action == "mixer.armTrack":
        return fl_mcp_session.handle_mixer_arm_track(params)
    elif action == "mixer.setTrackName":
        return fl_mcp_session.handle_mixer_set_track_name(params)
    elif action == "mixer.setTrackColor":
        return fl_mcp_session.handle_mixer_set_track_color(params)
    elif action == "mixer.setStereoSep":
        return fl_mcp_session.handle_mixer_set_stereo_sep(params)

    # Channel commands
    elif action == "channels.getCount":
        return fl_mcp_channels.handle_channels_get_count(params)
    elif action == "channels.getInfo":
        return fl_mcp_channels.handle_channels_get_info(params)
    elif action == "channels.getAll":
        return fl_mcp_channels.handle_channels_get_all()
    elif action == "channels.getSelected":
        return fl_mcp_channels.handle_channels_get_selected()
    elif action == "channels.select":
        return fl_mcp_channels.handle_channels_select(params)
    elif action == "channels.selectOne":
        return fl_mcp_channels.handle_channels_select_one(params)
    elif action == "channels.triggerNote":
        return fl_mcp_channels.handle_channels_trigger_note(params)
    elif action == "channels.setVolume":
        return fl_mcp_channels.handle_channels_set_volume(params)
    elif action == "channels.setPan":
        return fl_mcp_channels.handle_channels_set_pan(params)
    elif action == "channels.mute":
        return fl_mcp_channels.handle_channels_mute(params)
    elif action == "channels.solo":
        return fl_mcp_channels.handle_channels_solo(params)
    elif action == "channels.setName":
        return fl_mcp_channels.handle_channels_set_name(params)
    elif action == "channels.setColor":
        return fl_mcp_channels.handle_channels_set_color(params)
    elif action == "channels.routeToMixer":
        return fl_mcp_channels.handle_channels_route_to_mixer(params)

    # Step sequencer commands
    elif action == "channels.getGridBit":
        return fl_mcp_channels.handle_channels_get_grid_bit(params)
    elif action == "channels.setGridBit":
        return fl_mcp_channels.handle_channels_set_grid_bit(params)
    elif action == "channels.getStepSequence":
        return fl_mcp_channels.handle_channels_get_step_sequence(params)
    elif action in ("channels.setStepSequence", "channels.replaceStepSequence"):
        return fl_mcp_channels.handle_channels_set_step_sequence(params)

    # Plugin commands
    elif action == "plugins.isValid":
        return fl_mcp_plugins.handle_plugins_is_valid(params)
    elif action == "plugins.getName":
        return fl_mcp_plugins.handle_plugins_get_name(params)
    elif action == "plugins.getParamCount":
        return fl_mcp_plugins.handle_plugins_get_param_count(params)
    elif action == "plugins.getParams":
        return fl_mcp_plugins.handle_plugins_get_params(params)
    elif action == "plugins.getParamValue":
        return fl_mcp_plugins.handle_plugins_get_param_value(params)
    elif action == "plugins.setParamValue":
        return fl_mcp_plugins.handle_plugins_set_param_value(params)
    elif action == "plugins.getPresetCount":
        return fl_mcp_plugins.handle_plugins_get_preset_count(params)
    elif action == "plugins.nextPreset":
        return fl_mcp_plugins.handle_plugins_next_preset(params)
    elif action == "plugins.prevPreset":
        return fl_mcp_plugins.handle_plugins_prev_preset(params)
    elif action == "plugins.getColor":
        return fl_mcp_plugins.handle_plugins_get_color(params)

    # Pattern and playlist commands
    elif action == "patterns.getAll":
        return fl_mcp_session.handle_patterns_get_all()
    elif action == "patterns.set":
        return fl_mcp_session.handle_patterns_set(params)
    elif action == "playlist.getTracks":
        return fl_mcp_session.handle_playlist_get_tracks()
    elif action == "playlist.setTrack":
        return fl_mcp_session.handle_playlist_set_track(params)

    else:
        raise ValueError(f"Unknown action: {action}")
