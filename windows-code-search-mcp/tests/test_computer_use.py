"""Computer-use regression tests; never click or capture the actual desktop."""
from contextlib import nullcontext
from dataclasses import replace
from io import BytesIO
import time
import unittest
from unittest.mock import patch

import bootstrap  # noqa: F401
from fastmcp import Client, FastMCP
from PIL import Image

from distributed.models import DeviceConfig
from distributed.node_connection import NodeConnection
from distributed.routed_provider import RoutedNodeProvider
from extensions.computer_use import ComputerUseExtension, native
from extensions.computer_use.session import Frame, ScreenSession
from extensions.toolsets import Toolset, ToolsetsExtension


class ScreenTests(unittest.TestCase):
    def setUp(self):
        self.geometry = (-200, -50, 400, 300)
        self.front = (100, 42)
        self.image = Image.new("RGB", self.geometry[2:], "white")
        self.frame = Frame(self.geometry, self.front, self.image, (200, 150), time.monotonic()+90)
        self.session = ScreenSession()
        self.screen = self.enterContext(patch(
            "extensions.computer_use.session._screen",
            return_value=(self.geometry, self.front, self.image.copy()),
        ))
        for name, value in (("physical_pixels", nullcontext()), ("geometry", self.geometry),
                            ("foreground", self.front), ("point_target", self.front)):
            self.enterContext(patch.object(native, name, return_value=value))
        self.send = self.enterContext(patch.object(native, "click", return_value=2))

    def test_scaled_negative_origin_and_single_use(self):
        key = self.session.save(self.frame)["capture_id"]
        result = self.session.click(key, 10, 20, "left", 1)
        self.assertEqual((result["screen_x"], result["screen_y"]), (-179, -9))
        self.assertEqual(self.send.call_args.args[:4], (-179, -9, "left", 1))
        with self.assertRaisesRegex(ValueError, "used or expired"):
            self.session.click(key, 10, 20, "left", 1)
        self.send.assert_called_once()

    def test_expired_and_outside_bounds(self):
        key = self.session.save(replace(self.frame, expires=time.monotonic()-1))["capture_id"]
        with self.assertRaisesRegex(ValueError, "expired"):
            self.session.click(key, 1, 1, "left", 1)
        key = self.session.save(self.frame)["capture_id"]
        with self.assertRaisesRegex(ValueError, "within"):
            self.session.click(key, 200, 0, "left", 1)
        self.send.assert_not_called()

    def test_foreground_or_geometry_change(self):
        for geometry, front in ((self.geometry, (101, 43)), ((0, 0, 400, 300), self.front)):
            key = self.session.save(self.frame)["capture_id"]
            self.screen.return_value = geometry, front, self.image.copy()
            with self.assertRaisesRegex(RuntimeError, "changed"):
                self.session.click(key, 10, 20, "left", 1)
        self.send.assert_not_called()

    def test_changed_pixels_or_native_failure(self):
        changed = self.image.copy()
        changed.paste("black", (9, 28, 34, 55))
        self.screen.return_value = (self.geometry, self.front, changed)
        key = self.session.save(self.frame)["capture_id"]
        with self.assertRaisesRegex(RuntimeError, "near the click changed"):
            self.session.click(key, 10, 20, "left", 1)
        self.send.assert_not_called()
        self.screen.return_value = self.geometry, self.front, self.image.copy()
        key = self.session.save(self.frame)["capture_id"]
        self.send.side_effect = RuntimeError("SendInput failed")
        with self.assertRaisesRegex(RuntimeError, "SendInput failed"):
            self.session.click(key, 10, 20, "left", 1)


class NativeTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(native, "require_input"))
        self.enterContext(patch.object(native, "_key_state", return_value=0))
        self.enterContext(patch.object(native, "cursor", return_value=(10, 20)))
        self.move = self.enterContext(patch.object(native, "_set_cursor", return_value=1))
        self.send = self.enterContext(patch.object(native, "_send_input", return_value=2))

    def test_move_failure_never_clicks(self):
        self.move.return_value = 0
        with self.assertRaisesRegex(RuntimeError, "SetCursorPos failed"):
            native.click(10, 20, "left", 1, lambda: None)
        self.send.assert_not_called()

    def test_input_failure_not_reported_as_success(self):
        self.send.return_value = 0
        with self.assertRaisesRegex(RuntimeError, "0/2"):
            native.click(10, 20, "left", 1, lambda: None)

    def test_partial_press_released(self):
        self.send.side_effect = [1, 1]
        with self.assertRaisesRegex(RuntimeError, "1/2"):
            native.click(10, 20, "left", 1, lambda: None)
        self.assertEqual(self.send.call_count, 2)


class GatewayTests(unittest.IsolatedAsyncioTestCase):
    async def test_image_and_metadata_survive_routing(self):
        image = Image.new("RGB", (320, 240), "white")
        png = BytesIO()
        image.save(png, format="PNG")
        frame = Frame((0, 0, 320, 240), (10, 9), image, image.size, time.monotonic()+90)
        self.enterContext(patch("extensions.computer_use.capture", return_value=(frame, png.getvalue())))
        mocked = self.enterContext(patch.object(ScreenSession, "click_frame", return_value={"input_accepted": True}))
        node = FastMCP("node")
        ToolsetsExtension(Toolset("computer_use", "Computer use", ComputerUseExtension())).register(node, None)
        self.assertEqual({tool.name for tool in await node.list_tools()}, {"get_toolset", "call_toolset_tool"})
        device = DeviceConfig("host", "Test", "127.0.0.1", "local", 18000, transport="local")
        connection = NodeConnection(device, client_factory=lambda: Client(node))
        connection._install_schemas([tool.to_mcp_tool() for tool in await node.list_tools()])
        gateway = FastMCP("gateway", providers=[RoutedNodeProvider({"host": connection}, "host")])
        async with Client(gateway) as client:
            catalog = await client.call_tool("get_toolset", {"toolset": "computer_use"})
            self.assertEqual({item["tool_name"] for item in catalog.structured_content["tools"]},
                             {"Screenshot", "Click", "RunSteps", "InputStatus"})
            response = await client.call_tool("call_toolset_tool", {
                "toolset": "computer_use", "tool_name": "Screenshot",
            })
            self.assertTrue(any(c.type == "image" and c.mimeType == "image/png" for c in response.content))
            key = response.structured_content["capture_id"]
            result = await client.call_tool("call_toolset_tool", {
                "toolset": "computer_use", "tool_name": "Click",
                "arguments": {"capture_id": key, "x": 10, "y": 20},
            })
            self.assertTrue(result.structured_content["input_accepted"])
            self.assertEqual(mocked.call_args.args[1:], (10, 20, "left", 1))
