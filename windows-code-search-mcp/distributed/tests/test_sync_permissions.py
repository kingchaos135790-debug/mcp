"""Gateway checks every action in a sync request before contacting a device."""

from dataclasses import replace
import unittest

from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools.tool import ToolResult
from mcp.types import TextContent, ImageContent

from distributed.models import DeviceConfig
from distributed.node_connection import NodeConnection
from distributed.routed_provider import RoutedNodeProvider


CALL = "call_toolset_tool"
ALLOW = [
    CALL, "get_toolset", "sync.RunParallel", "sync.RunSynchronized", "sync.ScheduleAction",
    "sync.GetTimingReport", "recording.GetRecordingStatus", "view_image",
]
CORE = {"tool_name": "view_image", "arguments": {"path": "test.png"}}
PRIVATE = {"toolset": "recording", "tool_name": "GetRecordingStatus"}


def request(member="RunParallel", **params):
    return {"toolset": "sync", "tool_name": member, "arguments": params}


class SyncPermissionsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.device = DeviceConfig(
            "host", "Test", "127.0.0.1", "local", 18000, transport="local", allowed_tools=ALLOW,
        )
        self.connection = NodeConnection(self.device)

    def test_allowed_actions_preserve_dispatch_arguments(self):
        for value in [
            request(actions=[CORE, PRIVATE]),
            request("RunSynchronized", actions=[dict(CORE, toolset=""), PRIVATE]),
            request("ScheduleAction", action=PRIVATE),
            request("GetTimingReport", run_id="test"),
        ]:
            self.assertIs(self.connection.scoped_arguments(CALL, value), value)

    def test_clipped_sync_results_keep_following_frames(self):
        self.connection.max_result_chars = 4000
        response = ToolResult(content=[
            TextContent(type="text", text="X" * 6000),
            TextContent(type="text", text="omitted"),
            ImageContent(type="image", data="YQ==", mimeType="image/jpeg")])
        result = self.connection.clamp_tool_result(response)
        self.assertTrue(result.meta["windows-mcp/truncated"]["text"])
        self.assertEqual([c.type for c in result.content], ["text", "image"])

    def test_missing_outer_permissions(self):
        for permission in (CALL, "sync.RunParallel"):
            device = replace(self.device, allowed_tools=[entry for entry in ALLOW if entry != permission])
            with self.subTest(permission=permission), self.assertRaises(ValueError):
                NodeConnection(device).scoped_arguments(CALL, request(actions=[CORE]))

    def test_ungranted_nested_calls(self):
        for denied in [
            {"tool_name": "PowerShell"}, dict(CORE, tool_name="View_Image"),
            dict(PRIVATE, toolset="other"), dict(PRIVATE, tool_name="StartRecording"),
        ]:
            for value in [
                request(actions=[CORE, denied]),
                request("RunSynchronized", actions=[denied, PRIVATE]),
                request("ScheduleAction", action=denied),
            ]:
                with self.subTest(value=value), self.assertRaisesRegex(ValueError, "not allowed"):
                    self.connection.scoped_arguments(CALL, value)

    def test_block_recursive_dispatch_and_management_even_on_unrestricted_device(self):
        node = NodeConnection(replace(self.device, allowed_tools=None))
        for target in [
            {"toolset": "sync", "tool_name": "RunParallel", "arguments": {"actions": [PRIVATE]}},
            {"tool_name": CALL}, {"tool_name": "get_toolset"}, {"tool_name": "node_health"},
            {"tool_name": "list_devices"}, {"tool_name": "distributed_code_search"},
            {"tool_name": "device_health"}, {"tool_name": "recording.GetRecordingStatus"},
            dict(PRIVATE, tool_name="test.GetRecordingStatus"), dict(PRIVATE, toolset="sync.recording"),
            dict(PRIVATE, device_id="other"), dict(CORE, arguments={"device_id": "other"}),
        ]:
            with self.subTest(target=target), self.assertRaises(ValueError):
                node.scoped_arguments(CALL, request(actions=[target]))
        self.assertTrue(node.scoped_arguments(CALL, request(actions=[{"tool_name": "PowerShell"}])))

    def test_unrecognized_or_ambiguous_sync_schema(self):
        node = NodeConnection(replace(self.device, allowed_tools=[*ALLOW, "sync.NewOperation"]))
        for value in [
            request("NewOperation", actions=[CORE]), request("GetTimingReport", action=CORE),
            request("ScheduleAction", actions=[CORE]), request(action=CORE, actions=[CORE]),
            request(actions=[PRIVATE], device_id="other"), request(actions=[]),
            request(actions=[dict(CORE, toolset=None)]), request(actions=[dict(CORE, tool_name=True)]),
            request(actions=[dict(CORE, arguments="{}")]), request(actions=[None]),
            request(actions="[{}]"), request(actions=["{}"]), dict(request(), arguments="{}"),
        ]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                node.scoped_arguments(CALL, value)

    def test_existing_toolset_discovery_and_calls(self):
        self.assertEqual(self.connection.scoped_arguments(
            "get_toolset", {"members": ["recording.GetRecordingStatus", "recording.StartRecording"]},
        ), {"members": ["recording.GetRecordingStatus"]})
        self.assertEqual(self.connection.scoped_arguments(CALL, PRIVATE), PRIVATE)
        unrestricted = NodeConnection(replace(self.device, allowed_tools=None))
        self.assertEqual(unrestricted.scoped_arguments("get_toolset", {}), {})

    async def test_direct_connection_also_checks_before_contacting_node(self):
        node = NodeConnection(self.device, client_factory=lambda: self.fail("Unexpected node access"))
        with self.assertRaisesRegex(ValueError, "not allowed"):
            await node.call(CALL, request("ScheduleAction", action={"tool_name": "PowerShell"}))

    async def test_gateway_does_not_forward_any_part_of_denied_batch(self):
        received = []
        node = FastMCP("node")

        @node.tool()
        async def call_toolset_tool(toolset: str, tool_name: str, arguments: dict) -> str:
            received.append(arguments)
            return "received"

        connection = NodeConnection(self.device, client_factory=lambda: Client(node))
        connection._install_schemas([tool.to_mcp_tool() for tool in await node.list_tools()])
        gateway = FastMCP("gateway", providers=[RoutedNodeProvider({"host": connection}, "host")])
        async with Client(gateway) as client:
            with self.assertRaisesRegex(ToolError, "not allowed"):
                await client.call_tool(CALL, request(actions=[CORE, {"tool_name": "PowerShell"}]))
            self.assertEqual(received, [])
            await client.call_tool(CALL, request(actions=[CORE, PRIVATE]))
            self.assertEqual(received, [{"actions": [CORE, PRIVATE]}])
