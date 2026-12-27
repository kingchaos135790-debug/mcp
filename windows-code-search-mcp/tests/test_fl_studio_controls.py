"""Offline validation of the MCP schema and the bundled FL MIDI controller."""

from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import Mock, patch

from fastmcp import FastMCP
from pydantic import ValidationError

from extensions.fl_studio.registry import FLToolRegistry
from extensions.fl_studio.tools.channels import register_channel_tools
from extensions.fl_studio.tools.plugins import register_plugin_tools


HARDWARE = Path(__file__).resolve().parents[1] / "extensions/fl_studio/scripts/FLStudioMCP"


class ControlTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        api = {name: Mock() for name in ("channels", "midi", "mixer", "patterns", "playlist",
                                         "plugins", "transport")}
        with patch.dict(sys.modules, api), patch.object(sys, "path", [str(HARDWARE), *sys.path]):
            self.dispatch = runpy.run_path(str(HARDWARE / "device_FLStudioMCP.py"))["dispatch_command"]
        self.plugins = api["plugins"]
        self.plugins.getPluginName.return_value = "Test"
        self.patterns = api["patterns"]
        self.patterns.patternNumber.return_value = 3
        self.patterns.getPatternLength.return_value = 16
        self.grid = [False] * 15 + [True]
        self.channels = api["channels"]
        self.channels.channelCount.return_value = 2
        self.channels.getChannelName.return_value = "Test"
        self.channels.getGridBit.side_effect = lambda channel, i, use_global: int(self.grid[i])
        self.channels.setGridBit.side_effect = lambda channel, i, bit, use_global: self.grid.__setitem__(i, bool(bit))

    def make_node(self):
        self.bridge = Mock()
        self.bridge.send_command.side_effect = self.dispatch
        node = FastMCP("controls")
        registry = FLToolRegistry(node)
        register_plugin_tools(registry, self.bridge)
        register_channel_tools(registry, self.bridge)
        return node

    async def test_slot_schema_blocks_invalid_target_before_dispatch(self):
        node = self.make_node()
        tool = await node.get_tool("fl_next_preset")
        self.assertEqual(tool.parameters["properties"]["slot_index"]["minimum"], -1)
        with self.assertRaises(ValidationError):
            await tool.run({"index": 2, "slot_index": -2})
        self.bridge.send_command.assert_not_called()

    def test_controller_rejects_invalid_slots_without_touching_plugin(self):
        for action in ("nextPreset", "prevPreset", "setParamValue", "getName"):
            for slot in (-2, False, -1.5):
                with self.subTest(action=action, slot=slot), self.assertRaisesRegex(ValueError, "slot_index"):
                    self.dispatch("plugins." + action, {"index": 2, "plugin_index": 2, "slot_index": slot})
        self.assertEqual(self.plugins.mock_calls, [])

    def test_channel_and_mixer_stay_distinct(self):
        self.dispatch("plugins.nextPreset", {"index": 2, "use_global": False})
        self.plugins.nextPreset.assert_called_once_with(2, -1, False)
        self.dispatch("plugins.prevPreset", {"index": 2, "slot_index": 0, "use_global": False})
        self.plugins.prevPreset.assert_called_once_with(2, 0, True)

    def test_partial_and_malformed_replacements_are_rejected_before_writes(self):
        for action in ("channels.setStepSequence", "channels.replaceStepSequence"):
            for pattern in ([], [True] * 4, [False] * 17, [True] * 15 + [1]):
                with self.subTest(action=action, pattern=pattern), self.assertRaisesRegex(ValueError, "16"):
                    self.dispatch(action, {"channel": 1, "pattern": pattern})
        self.channels.setGridBit.assert_not_called()
        self.assertTrue(self.grid[15])

    async def test_replacement_uses_current_length_and_clears_last_step(self):
        node = self.make_node()
        self.grid += [False] * 7 + [True]
        self.patterns.getPatternLength.return_value = len(self.grid)
        read = await node.get_tool("fl_get_step_sequence")
        result = await read.run({"channel": 1, "steps": None})
        self.assertEqual(result.structured_content["result"], self.grid)
        replacement = [True] + [False] * 23
        write = await node.get_tool("fl_set_step_sequence")
        result = await write.run({"channel": 1, "pattern": replacement})
        self.bridge.send_command.assert_called_with("channels.replaceStepSequence",
                                                    {"channel": 1, "pattern": replacement})
        self.patterns.getPatternLength.assert_called_with(3)
        self.assertEqual(self.grid, replacement)
        self.assertIn("1/24", result.content[0].text)

    def test_controller_rejects_missing_or_unsupported_spans(self):
        for steps in (0, -1, 513, True):
            with self.assertRaises(ValueError):
                self.dispatch("channels.getStepSequence", {"channel": 1, "steps": steps})
            self.patterns.getPatternLength.return_value = steps
            with self.assertRaises(ValueError):
                self.dispatch("channels.replaceStepSequence", {"channel": 1, "pattern": [False]})
        self.channels.getGridBit.assert_not_called()
        self.channels.setGridBit.assert_not_called()

    def test_ignored_step_writes_do_not_report_success(self):
        self.channels.setGridBit.side_effect = None
        with self.assertRaisesRegex(RuntimeError, "did not apply"):
            self.dispatch("channels.replaceStepSequence", {"channel": 1, "pattern": [False] * 16})


if __name__ == "__main__":
    unittest.main()
