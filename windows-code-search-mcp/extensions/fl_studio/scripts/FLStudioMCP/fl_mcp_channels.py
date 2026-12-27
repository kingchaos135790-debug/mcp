"""FL Studio channels handlers adapted from karl-andres/fl-studio-mcp (MIT)."""

import channels
import midi
import patterns


# Channel

def handle_channels_get_count(params: dict) -> dict:
    """Get number of channels."""
    global_count = params.get("global_count", True)
    return {"count": channels.channelCount(global_count)}


def handle_channels_get_info(params: dict) -> dict:
    """Get info about a channel."""
    index = params.get("index", 0)
    use_global = params.get("use_global", True)

    return {
        "index": index,
        "name": channels.getChannelName(index, use_global),
        "color": hex(channels.getChannelColor(index, use_global)),
        # getChannelVolume's 2nd argument is mode (True returns dB), NOT useGlobalIndex:
        # getChannelVolume(index, mode, useGlobalIndex).
        "volume": channels.getChannelVolume(index, False, use_global),
        "pan": channels.getChannelPan(index, use_global),
        "pitch": channels.getChannelPitch(index, useGlobalIndex=use_global),
        "is_muted": channels.isChannelMuted(index, use_global) == 1,
        "is_solo": channels.isChannelSolo(index, use_global) == 1,
        "is_selected": channels.isChannelSelected(index, use_global) == 1,
        "target_fx_track": channels.getTargetFxTrack(index, use_global),
    }


def handle_channels_get_all() -> dict:
    """Get info about all channels."""
    channels_list = []
    count = channels.channelCount(True)

    for i in range(count):
        channels_list.append({
            "index": i,
            "name": channels.getChannelName(i, True),
            "is_muted": channels.isChannelMuted(i, True) == 1,
            "is_selected": channels.isChannelSelected(i, True) == 1,
            "target_fx_track": channels.getTargetFxTrack(i, True),
        })

    return {"channels": channels_list}


def handle_channels_get_selected() -> dict:
    """Get currently selected channel."""
    index = channels.selectedChannel(canBeNone=True, indexGlobal=True)

    if index is None or index < 0:
        return {"channel": None}

    return {
        "channel": {
            "index": index,
            "name": channels.getChannelName(index, True),
            "volume": channels.getChannelVolume(index, False, True),
            "pan": channels.getChannelPan(index, True),
            "is_muted": channels.isChannelMuted(index, True) == 1,
            "is_solo": channels.isChannelSolo(index, True) == 1,
        }
    }


def handle_channels_select(params: dict) -> dict:
    """Select/deselect a channel."""
    index = params.get("index", 0)
    select = params.get("select", True)
    channels.selectChannel(index, 1 if select else 0, True)
    return {
        "selected": select,
        "channel_name": channels.getChannelName(index, True),
    }


def handle_channels_select_one(params: dict) -> dict:
    """Select only one channel, deselecting others."""
    index = params.get("index", 0)
    channels.selectOneChannel(index, True)
    return {"channel_name": channels.getChannelName(index, True)}


def handle_channels_trigger_note(params: dict) -> dict:
    """Trigger a MIDI note on a channel."""
    channel = params.get("channel", 0)
    note = params.get("note", 60)
    velocity = params.get("velocity", 100)
    midi_channel = params.get("midi_channel", -1)
    channels.midiNoteOn(channel, note, velocity, midi_channel)
    return {"triggered": True, "note": note, "velocity": velocity}


def handle_channels_set_volume(params: dict) -> dict:
    """Set channel volume."""
    index = params.get("index", 0)
    volume = params.get("volume", 0.8)
    # setChannelVolume's 3rd argument is pickupMode, NOT useGlobalIndex:
    # setChannelVolume(index, volume, pickupMode, useGlobalIndex).
    channels.setChannelVolume(index, volume, midi.PIM_None, True)
    return {
        "volume": channels.getChannelVolume(index, False, True),
        "channel_name": channels.getChannelName(index, True),
    }


def handle_channels_set_pan(params: dict) -> dict:
    """Set channel pan."""
    index = params.get("index", 0)
    pan = params.get("pan", 0.0)
    # Same argument order as setChannelVolume: (index, pan, pickupMode, useGlobalIndex).
    channels.setChannelPan(index, pan, midi.PIM_None, True)
    return {
        "pan": channels.getChannelPan(index, True),
        "channel_name": channels.getChannelName(index, True),
    }


def handle_channels_mute(params: dict) -> dict:
    """Mute/unmute channel."""
    index = params.get("index", 0)
    muted = params.get("muted")  # None = toggle

    if muted is None:
        channels.muteChannel(index, -1, True)
    else:
        channels.muteChannel(index, 1 if muted else 0, True)

    return {
        "is_muted": channels.isChannelMuted(index, True) == 1,
        "channel_name": channels.getChannelName(index, True),
    }


def handle_channels_solo(params: dict) -> dict:
    """Solo/unsolo channel."""
    index = params.get("index", 0)
    solo = params.get("solo")  # None = toggle

    if solo is None:
        channels.soloChannel(index, -1, True)
    else:
        channels.soloChannel(index, 1 if solo else 0, True)

    return {
        "is_solo": channels.isChannelSolo(index, True) == 1,
        "channel_name": channels.getChannelName(index, True),
    }


def handle_channels_set_name(params: dict) -> dict:
    """Set channel name."""
    index = params.get("index", 0)
    name = params.get("name", "")
    channels.setChannelName(index, name, True)
    return {"name": name}


def handle_channels_set_color(params: dict) -> dict:
    """Set channel color."""
    index = params.get("index", 0)
    r = params.get("r", 0)
    g = params.get("g", 0)
    b = params.get("b", 0)
    # FL Studio's scripting API takes 0xRRGGBB
    color = (r << 16) | (g << 8) | b
    channels.setChannelColor(index, color, True)
    return {"color": f"RGB({r}, {g}, {b})"}


def handle_channels_route_to_mixer(params: dict) -> dict:
    """Route channel to mixer track."""
    channel_index = params.get("channel_index", 0)
    mixer_track = params.get("mixer_track", 0)
    channels.setTargetFxTrack(channel_index, mixer_track, True)
    return {
        "channel_name": channels.getChannelName(channel_index, True),
        "mixer_track": mixer_track,
    }


# Step Sequencer

def handle_channels_get_grid_bit(params: dict) -> dict:
    """Get whether a step is active."""
    channel = params.get("channel", 0)
    position = params.get("position", 0)
    return {"value": channels.getGridBit(channel, position, True) == 1}


def handle_channels_set_grid_bit(params: dict) -> dict:
    """Set a step on or off."""
    channel = params.get("channel", 0)
    position = params.get("position", 0)
    value = params.get("value", False)
    channels.setGridBit(channel, position, 1 if value else 0, True)
    return {
        "value": value,
        "channel_name": channels.getChannelName(channel, True),
    }


def _pattern_steps() -> int:
    steps = patterns.getPatternLength(patterns.patternNumber())
    if type(steps) is not int or not 1 <= steps <= 512:
        raise ValueError("Cannot determine a current pattern length of 1-512 steps.")
    return steps


def _read_steps(channel, steps):
    return [channels.getGridBit(channel, i, True) == 1 for i in range(steps)]


def handle_channels_get_step_sequence(params: dict) -> dict:
    """Read a bounded span or the whole current pattern."""
    channel = params.get("channel", 0)
    steps = params.get("steps", 16)
    if steps is None:
        steps = _pattern_steps()
    if type(steps) is not int or not 1 <= steps <= 512:
        raise ValueError("steps must be an integer from 1 to 512.")
    return {"sequence": _read_steps(channel, steps)}


def handle_channels_set_step_sequence(params: dict) -> dict:
    """Reject ambiguous writes before changing any step in the current pattern."""
    channel = params.get("channel")
    pattern = params.get("pattern")
    if type(channel) is not int or not 0 <= channel < channels.channelCount(True):
        raise ValueError("Use a valid global channel index.")
    steps = _pattern_steps()
    if not isinstance(pattern, list) or len(pattern) != steps or any(type(bit) is not bool for bit in pattern):
        raise ValueError(f"The current pattern requires exactly {steps} boolean steps. "
                         "Use fl_set_grid_bit to edit a single step.")

    before = _read_steps(channel, steps)
    for i, value in enumerate(pattern):
        if value != before[i]:
            channels.setGridBit(channel, i, int(value), True)
    if _read_steps(channel, steps) != pattern:
        raise RuntimeError("FL Studio did not apply the complete sequence. Check the channel before retrying.")
    return {
        "active_steps": sum(pattern),
        "total_steps": steps,
        "channel_name": channels.getChannelName(channel, True),
    }
