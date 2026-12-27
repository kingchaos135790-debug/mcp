"""Guarded batch regressions; no real desktop input in unit tests."""
from contextlib import nullcontext
from io import BytesIO
from threading import Event
import time
import unittest
from unittest.mock import patch

import bootstrap  # noqa: F401
from fastmcp import Client, FastMCP
from PIL import Image

from extensions.computer_use import ComputerUseExtension, native
from extensions.computer_use.batch import ClickStep, KeyStep, TextStep, WaitStep, run_steps
from extensions.computer_use.session import Frame, ScreenSession
from extensions.toolsets import Toolset, ToolsetsExtension


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.image = Image.new("RGB", (400, 300), "white")
        self.frame = Frame((0, 0, 400, 300), (10, 20), self.image, self.image.size,
                           time.monotonic()+90, (11, 20))
        self.screen = ScreenSession()
        self.key = self.screen.save(self.frame)["capture_id"]
        self.cancelled = Event()
        self.fresh = self.enterContext(patch("extensions.computer_use.session._screen",
                                             return_value=(self.frame.geometry, self.frame.foreground,
                                                           self.image.copy())))
        for name, value in (("physical_pixels", nullcontext()), ("geometry", self.frame.geometry),
                            ("foreground", self.frame.foreground), ("point_target", self.frame.foreground),
                            ("keyboard_focus", self.frame.focus)):
            self.enterContext(patch.object(native, name, return_value=value))
        self.enterContext(patch.object(native, "require_input"))
        self.send = self.enterContext(patch.object(native, "click", side_effect=self.click))
        self.type = self.enterContext(patch.object(native, "type_text", side_effect=self.type_text))
        self.keys = self.enterContext(patch.object(native, "shortcut",
                                                    side_effect=lambda keys, verify: (verify(), 2)[1]))
        self.enterContext(patch("extensions.computer_use.batch.capture",
                                return_value=(self.frame, b"fake-png")))

    def click(self, x, y, button, clicks, verify):
        verify()
        return 2*clicks

    def type_text(self, value, verify):
        verify()
        return 2*len(value)

    def test_click_type_key_and_final_capture(self):
        result = run_steps(self.screen, self.key, [
            ClickStep(action="click", x=30, y=40),
            TextStep(action="type_text", text="Surge XT"),
            KeyStep(action="key", shortcut="ENTER"),
            WaitStep(action="wait", milliseconds=50),
        ], self.cancelled)
        self.assertEqual(result.meta["status"], "completed")
        self.assertEqual(result.meta["completed_steps"], 4)
        self.assertEqual(result.meta["results"][1]["events_sent"], 16)
        self.assertNotEqual(result.meta["capture"]["capture_id"], self.key)
        self.assertTrue(result.png)
        self.send.assert_called_once()
        self.type.assert_called_once()
        self.keys.assert_called_once()
        with self.assertRaisesRegex(ValueError, "used or expired"):
            self.screen.consume(self.key)

    def test_changed_second_click_stops_before_input(self):
        changed = self.image.copy()
        changed.paste("black", (85, 85, 115, 115))
        self.fresh.side_effect = [(self.frame.geometry, self.frame.foreground, self.image.copy()),
                                  (self.frame.geometry, self.frame.foreground, changed)]
        result = run_steps(self.screen, self.key, [
            ClickStep(action="click", x=10, y=20),
            ClickStep(action="click", x=100, y=100),
            KeyStep(action="key", shortcut="ENTER"),
        ], self.cancelled)
        self.assertEqual(result.meta["status"], "blocked")
        self.assertEqual(result.meta["completed_steps"], 1)
        self.assertEqual(result.meta["failed_step"], 1)
        self.send.assert_called_once()
        self.keys.assert_not_called()

    def test_preflight_rejects_invalid_later_step(self):
        with self.assertRaisesRegex(ValueError, "within"):
            run_steps(self.screen, self.key, [
                ClickStep(action="click", x=10, y=20),
                ClickStep(action="click", x=900, y=20),
            ], self.cancelled)
        self.send.assert_not_called()

    def test_focus_change_blocks_key(self):
        native.keyboard_focus.return_value = (99, 20)
        result = run_steps(self.screen, self.key, [KeyStep(action="key", shortcut="ENTER")],
                           self.cancelled)
        self.assertEqual(result.meta["completed_steps"], 0)
        self.assertIn("focus changed", result.meta["error"])

    def test_cancellation_stops_remaining_steps(self):
        def click(x, y, button, clicks, verify):
            verify()
            self.cancelled.set()
            return 2
        self.send.side_effect = click
        result = run_steps(self.screen, self.key, [
            ClickStep(action="click", x=10, y=20),
            ClickStep(action="click", x=90, y=100),
        ], self.cancelled)
        self.assertEqual(result.meta["completed_steps"], 1)
        self.assertEqual(result.meta["status"], "blocked")
        self.assertIsNone(result.png)
        self.send.assert_called_once()


class BatchRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_validated_union_and_image_return(self):
        image = Image.new("RGB", (320, 240), "white")
        png = BytesIO()
        image.save(png, format="PNG")
        frame = Frame((0, 0, 320, 240), (10, 9), image, image.size, time.monotonic()+90)
        self.enterContext(patch("extensions.computer_use.capture", return_value=(frame, png.getvalue())))
        self.enterContext(patch("extensions.computer_use.batch.capture", return_value=(frame, png.getvalue())))
        self.enterContext(patch.object(ScreenSession, "click_frame", return_value={"input_accepted":True}))
        self.enterContext(patch.object(native, "physical_pixels", return_value=nullcontext()))
        self.enterContext(patch.object(native, "keyboard_focus", return_value=frame.focus))
        node = FastMCP("node")
        ToolsetsExtension(Toolset("computer_use", "Computer use", ComputerUseExtension())).register(node, None)
        async with Client(node) as client:
            screenshot = await client.call_tool("call_toolset_tool", {
                "toolset":"computer_use", "tool_name":"Screenshot"})
            result = await client.call_tool("call_toolset_tool", {
                "toolset":"computer_use", "tool_name":"RunSteps",
                "arguments":{"capture_id":screenshot.structured_content["capture_id"],
                             "steps":[{"action":"click", "x":10, "y":20},
                                      {"action":"wait", "milliseconds":50}]}})
            self.assertEqual(result.structured_content["completed_steps"], 2)
            self.assertTrue(any(c.type == "image" for c in result.content))
