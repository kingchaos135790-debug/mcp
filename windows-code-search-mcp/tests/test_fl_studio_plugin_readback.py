"""Exercise plugin writes through FastMCP with a delayed FL controller."""
import unittest
from unittest.mock import Mock, call

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from extensions.fl_studio.registry import FLToolRegistry
from extensions.fl_studio.tools.plugins import register_plugin_tools


def sample(value, display, name="Bass"):
    return {"index": 3, "name": name, "value": value, "value_string": display}


class PluginReadbackTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.node = FastMCP("readback")
        self.bridge = Mock()
        self.send = self.bridge.send_command
        register_plugin_tools(FLToolRegistry(self.node), self.bridge)
        self.before = sample(.2, "20.0% ")
        self.ack = {"value": .15, "value_string": "20.0% ", "name": "Bass"}
        self.fresh = sample(.15, "15.0% ")

    async def write(self, *reads, value=.15, slot=0):
        self.send.side_effect = [self.before, self.ack, *reads]
        result = await self.node.call_tool("fl_set_plugin_param_value", {
            "plugin_index": 1, "param_index": 3, "slot_index": slot,
            "use_global_index": False, "value": value,
        })
        return result.structured_content["result"]

    def assert_single_write(self):
        actions = [event.args[0] for event in self.send.call_args_list]
        self.assertEqual(actions.count("plugins.setParamValue"), 1)

    async def test_stale_mixer_display_and_first_read_then_fresh(self):
        message = await self.write(sample(.15, "20.0%"), self.fresh, self.fresh)
        self.assertIn("15.0%", message)
        self.assertNotIn("20.0%", message)
        self.assertIn("0.1500", message)
        address = dict(plugin_index=1, param_index=3, slot_index=0, use_global=False)
        read = call("plugins.getParamValue", address)
        write = call("plugins.setParamValue", {**address, "value": .15})
        self.assertEqual(self.send.call_args_list, [read, write, read, read, read])

    async def test_delayed_numeric_update_on_channel(self):
        message = await self.write(self.before, self.fresh, self.fresh, slot=-1)
        self.assertIn("15.0%", message)
        self.assert_single_write()
        for event in self.send.call_args_list:
            self.assertEqual(event.args[1]["slot_index"], -1)
            self.assertFalse(event.args[1]["use_global"])

    async def test_display_may_advance_before_numeric_value(self):
        early = sample(.2, "15.0%")
        message = await self.write(early, early, self.fresh)
        self.assertIn("0.1500", message)
        self.assertNotIn("0.2000", message)
        self.assert_single_write()

    async def test_persistently_old_or_unsettled_display_is_omitted(self):
        for displays in [("20.0%",) * 3, ("17%", "16%", "15.8%"), ("",) * 3]:
            with self.subTest(displays=displays):
                self.send.reset_mock()
                message = await self.write(*(sample(.15, text) for text in displays))
                self.assertIn("0.1500", message)
                self.assertIn("unconfirmed", message)
                self.assertNotIn("%", message)
                self.assert_single_write()

    async def test_quantized_value_is_reported_as_observed(self):
        rounded = sample(.16, "16%")
        message = await self.write(rounded, rounded)
        self.assertIn("0.1600", message)
        self.assertIn("requested 0.1500", message)
        self.assertIn("16%", message)

    async def test_no_op_can_keep_its_display(self):
        message = await self.write(self.before, self.before, value=.2)
        self.assertIn("20.0%", message)

    async def test_failed_readback_never_replays_a_write(self):
        for error in (TimeoutError("expired"), sample(.15, "15%", "Depth"), {}, sample(float("nan"), "")):
            with self.subTest(error=error):
                self.send.reset_mock()
                with self.assertRaisesRegex(ToolError, "acknowledged.*verification failed"):
                    await self.write(error)
                self.assert_single_write()

    async def test_rejected_write_is_not_retried(self):
        self.ack = RuntimeError("write rejected")
        with self.assertRaisesRegex(ToolError, "write rejected"):
            await self.write()
        self.assert_single_write()
        self.assertEqual(self.send.call_count, 2)


if __name__ == "__main__":
    unittest.main()
