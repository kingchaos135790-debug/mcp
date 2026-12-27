"""Plugin control tools for FL Studio.

NOTE: These tools can only control EXISTING plugins. FL Studio's scripting API
does not support loading new plugins programmatically.
"""

from __future__ import annotations

import math
import time
from typing import TYPE_CHECKING, Annotated

from pydantic import Field

if TYPE_CHECKING:
    from ..bridge import FLStudioBridge
    from ..registry import FLToolRegistry


PluginSlot = Annotated[int, Field(strict=True, ge=-1)]


def _read_parameter(bridge: FLStudioBridge, address: dict) -> tuple[str, float, str]:
    result = bridge.send_command("plugins.getParamValue", address)
    value = result.get("value")
    name = result.get("name") or ""
    display = result.get("value_string") or ""
    if (
        result.get("index") != address["param_index"]
        or type(value) not in (int, float)
        or not math.isfinite(value)
        or not isinstance(name, str)
        or not isinstance(display, str)
    ):
        raise RuntimeError("Invalid plugin parameter readback.")
    return name, value, display.strip()


def _set_parameter(bridge: FLStudioBridge, address: dict, value: float) -> str:
    """Write once. FL can return the old display string in the same MIDI callback."""
    name, initial, old_display = _read_parameter(bridge, address)
    ack = bridge.send_command("plugins.setParamValue", {**address, "value": value})
    label = name or f"#{address['param_index']}"
    previous = None
    try:
        if (ack.get("name") or "") != name:
            raise RuntimeError("Parameter changed during write.")
        # Each read runs in a fresh controller callback under the original dispatch
        # deadline. Give delayed VST labels a chance to catch up with the number.
        for delay in (0, 0.03, 0.07):
            if delay:
                time.sleep(delay)
            current, actual, display = _read_parameter(bridge, address)
            if current != name:
                raise RuntimeError("Parameter changed during readback.")
            message = f"Parameter '{label}' read back as {actual:.4f} (normalized)"
            if not math.isclose(actual, value, abs_tol=1e-5):
                message += f", requested {value:.4f}"
            # A delayed number can lag the label too. Require both to change
            # unless the caller explicitly requested the value already present.
            changed = actual != initial and display != old_display
            unchanged = actual == initial == value
            if display and previous == (actual, display) and (changed or unchanged):
                return f"{message}. Display reads {display}."
            previous = actual, display
    except (RuntimeError, OSError, ValueError) as exc:
        raise RuntimeError(
            "FL Studio acknowledged the write but verification failed. "
            "Check fl_get_plugin_param_value before repeating the edit."
        ) from exc
    return f"{message}. Display unconfirmed. Check fl_get_plugin_param_value."


def register_plugin_tools(tools: FLToolRegistry, bridge: FLStudioBridge) -> None:
    """Register plugin control tools with the MCP server."""

    @tools.tool()
    def fl_is_plugin_valid(
        index: int,
        slot_index: PluginSlot = -1,
        use_global_index: bool = True
    ) -> bool:
        """Check if a plugin exists at the given location.

        For channel rack plugins, use just index.
        For mixer effect plugins, use index as mixer track and slot_index as effect slot.

        Args:
            index: Channel index (global) or mixer track index
            slot_index: Effect slot index for mixer plugins (-1 for channel rack)
            use_global_index: Whether to use global channel indexing
        """
        result = bridge.send_command("plugins.isValid", {
            "index": index,
            "slot_index": slot_index,
            "use_global": use_global_index,
        })

        return result.get("valid", False)

    @tools.tool()
    def fl_get_plugin_name(
        index: int,
        slot_index: PluginSlot = -1,
        use_global_index: bool = True
    ) -> str:
        """Get the name of a plugin.

        Args:
            index: Channel index (global) or mixer track index
            slot_index: Effect slot index for mixer plugins (-1 for channel rack)
            use_global_index: Whether to use global channel indexing
        """
        result = bridge.send_command("plugins.getName", {
            "index": index,
            "slot_index": slot_index,
            "use_global": use_global_index,
        })

        return result.get("name", "")

    @tools.tool()
    def fl_get_plugin_param_count(
        index: int,
        slot_index: PluginSlot = -1,
        use_global_index: bool = True
    ) -> int:
        """Get the number of parameters a plugin has.

        Args:
            index: Channel index (global) or mixer track index
            slot_index: Effect slot index for mixer plugins (-1 for channel rack)
            use_global_index: Whether to use global channel indexing
        """
        result = bridge.send_command("plugins.getParamCount", {
            "index": index,
            "slot_index": slot_index,
            "use_global": use_global_index,
        })

        return result.get("count", 0)

    @tools.tool()
    def fl_get_plugin_params(
        index: int,
        slot_index: PluginSlot = -1,
        use_global_index: bool = True,
        max_params: Annotated[int, Field(strict=True, ge=1, le=50)] = 50,
        offset: Annotated[int, Field(strict=True, ge=0)] = 0,
    ) -> list[dict]:
        """Read a page of plugin parameters and values. Use fl_get_plugin_param_count
        and advance offset by max_params to inspect large synths like Surge XT.

        Args:
            index: Channel index (global) or mixer track index
            slot_index: Effect slot index for mixer plugins (-1 for channel rack)
            use_global_index: Whether to use global channel indexing
            max_params: Page size, 1-50 (default 50)
            offset: Starting parameter index (default 0)
        """
        result = bridge.send_command("plugins.getParams", {
            "index": index,
            "slot_index": slot_index,
            "use_global": use_global_index,
            "max_params": max_params,
            "offset": offset,
        })

        return result.get("params", [])

    @tools.tool()
    def fl_get_plugin_param_value(
        param_index: int,
        plugin_index: int,
        slot_index: PluginSlot = -1,
        use_global_index: bool = True
    ) -> dict:
        """Get the value of a specific plugin parameter.

        Args:
            param_index: Parameter index
            plugin_index: Channel index (global) or mixer track index
            slot_index: Effect slot index for mixer plugins (-1 for channel rack)
            use_global_index: Whether to use global channel indexing
        """
        result = bridge.send_command("plugins.getParamValue", {
            "param_index": param_index,
            "plugin_index": plugin_index,
            "slot_index": slot_index,
            "use_global": use_global_index,
        })

        return {
            "index": result.get("index", param_index),
            "name": result.get("name", ""),
            "value": result.get("value", 0),
            "value_string": result.get("value_string", ""),
        }

    @tools.tool()
    def fl_set_plugin_param_value(
        param_index: int,
        value: float,
        plugin_index: int,
        slot_index: PluginSlot = -1,
        use_global_index: bool = True
    ) -> str:
        """Set a plugin parameter once and read back its actual value.
        The display text is included only when verified on subsequent reads.

        Args:
            param_index: Parameter index
            value: New value (typically 0.0 to 1.0, but depends on parameter)
            plugin_index: Channel index (global) or mixer track index
            slot_index: Effect slot index for mixer plugins (-1 for channel rack)
            use_global_index: Whether to use global channel indexing
        """
        address = {
            "param_index": param_index,
            "plugin_index": plugin_index,
            "slot_index": slot_index,
            "use_global": use_global_index,
        }
        return _set_parameter(bridge, address, value)

    @tools.tool()
    def fl_get_preset_count(
        index: int,
        slot_index: PluginSlot = -1,
        use_global_index: bool = True
    ) -> int:
        """Get the number of presets available for a plugin.

        Args:
            index: Channel index (global) or mixer track index
            slot_index: Effect slot index for mixer plugins (-1 for channel rack)
            use_global_index: Whether to use global channel indexing
        """
        result = bridge.send_command("plugins.getPresetCount", {
            "index": index,
            "slot_index": slot_index,
            "use_global": use_global_index,
        })

        return result.get("count", 0)

    @tools.tool()
    def fl_next_preset(
        index: int,
        slot_index: PluginSlot = -1,
        use_global_index: bool = True
    ) -> str:
        """Switch to the next preset for a plugin.

        Args:
            index: Channel index (global) or mixer track index
            slot_index: Effect slot index for mixer plugins (-1 for channel rack)
            use_global_index: Whether to use global channel indexing
        """
        result = bridge.send_command("plugins.nextPreset", {
            "index": index,
            "slot_index": slot_index,
            "use_global": use_global_index,
        })

        plugin_name = result.get("plugin_name", "Plugin")
        return f"Switched '{plugin_name}' to next preset"

    @tools.tool()
    def fl_prev_preset(
        index: int,
        slot_index: PluginSlot = -1,
        use_global_index: bool = True
    ) -> str:
        """Switch to the previous preset for a plugin.

        Args:
            index: Channel index (global) or mixer track index
            slot_index: Effect slot index for mixer plugins (-1 for channel rack)
            use_global_index: Whether to use global channel indexing
        """
        result = bridge.send_command("plugins.prevPreset", {
            "index": index,
            "slot_index": slot_index,
            "use_global": use_global_index,
        })

        plugin_name = result.get("plugin_name", "Plugin")
        return f"Switched '{plugin_name}' to previous preset"

    @tools.tool()
    def fl_get_plugin_color(
        index: int,
        slot_index: PluginSlot = -1,
        use_global_index: bool = True
    ) -> str:
        """Get the color of a plugin.

        Args:
            index: Channel index (global) or mixer track index
            slot_index: Effect slot index for mixer plugins (-1 for channel rack)
            use_global_index: Whether to use global channel indexing
        """
        result = bridge.send_command("plugins.getColor", {
            "index": index,
            "slot_index": slot_index,
            "use_global": use_global_index,
        })

        return result.get("color", "0x0")
