"""Public toolset behavior, access boundaries and routed calls."""

from dataclasses import replace
import unittest
from unittest.mock import patch

import bootstrap  # noqa: F401
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools.tool import ToolResult
from mcp.types import TextContent, ToolAnnotations

from distributed.models import DeviceConfig
from distributed.node_connection import NodeConnection
from distributed.routed_provider import RoutedNodeProvider
from extensions.toolsets import Toolset, ToolsetsExtension


class SampleExtension:
    def __init__(self, label, events):
        self.label = label
        self.events = events

    def register(self, mcp, context):
        @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
        def lookup(index: int, verbose: bool = False) -> dict:
            """Read a named entry."""
            return {"source": self.label, "index": index, "verbose": verbose}

        @mcp.tool(output_schema=None)
        async def submit(value: str) -> ToolResult:
            """Update an entry."""
            self.events.append(value)
            if value == "fail":
                raise ToolError("failed after write")
            return ToolResult(
                content=[TextContent(type="text", text="saved")],
                structured_content={"item": value},
                meta={"source": self.label},
            )

    async def start(self, context):
        self.events.append(f"start {self.label}")

    async def stop(self, context):
        self.events.append(f"stop {self.label}")


class ToolsetTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.events = []
        self.first = Toolset("first", "Example A", SampleExtension("A", self.events))
        self.second = Toolset("second", "Example B", SampleExtension("B", self.events))
        self.extension = ToolsetsExtension(self.first, self.second)
        self.node = FastMCP("node")
        self.extension.register(self.node, None)

        @self.node.tool()
        def core_tool() -> str:
            self.events.append("core")
            return "core"

    def test_reject_duplicate_and_ambiguous_names(self):
        with self.assertRaises(ValueError):
            ToolsetsExtension(self.first, self.first)
        with self.assertRaises(ValueError):
            ToolsetsExtension(replace(self.first, name="first.second"))

    async def test_lifecycle(self):
        await self.extension.start(None)
        await self.extension.stop(None)
        self.assertEqual(self.events, ["start A", "start B", "stop B", "stop A"])

    async def test_catalog_and_search_do_not_execute_members(self):
        async with Client(self.node) as client:
            self.assertEqual({t.name for t in await client.list_tools()},
                             {"get_toolset", "call_toolset_tool", "core_tool"})
            self.assertIsNone(await self.node.get_tool("lookup"))
            root = await client.call_tool("get_toolset", {"limit": 1})
            self.assertEqual(root.structured_content["next_offset"], 1)
            self.assertEqual(root.structured_content["total"], 2)
            search = await client.call_tool("get_toolset", {"toolset": "first", "query": "NAMED"})
            items = search.structured_content["tools"]
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["required"], ["index"])
            self.assertEqual(items[0]["tool_name"], "lookup")
            detail = await client.call_tool("get_toolset", {"toolset": "second", "tool_name": "lookup"})
            self.assertFalse(detail.structured_content["inputSchema"]["properties"]["verbose"]["default"])
            self.assertEqual(self.events, [])

    async def test_same_name_in_two_toolsets_and_original_results(self):
        async with Client(self.node) as client:
            for group, label in (("first", "A"), ("second", "B")):
                result = await client.call_tool("call_toolset_tool", {
                    "toolset": group, "tool_name": "lookup", "arguments": {"index": 7},
                })
                self.assertEqual(result.structured_content, {"source": label, "index": 7, "verbose": False})
        result = await self.node.call_tool("call_toolset_tool", {
            "toolset": "first", "tool_name": "submit", "arguments": {"value": "test"},
        })
        self.assertEqual(result.meta["source"], "A")
        self.assertEqual(result.content[0].text, "saved")
        self.assertEqual(result.structured_content, {"item": "test"})
        self.assertEqual(self.events, ["test"])

    async def test_invalid_input_and_no_parent_or_recursive_dispatch(self):
        with patch("fastmcp.server.server.logger.exception"):
            async with Client(self.node) as client:
                for group, name, args in (
                    ("missing", "lookup", {"index": 1}),
                    ("first", "lookup", {}),
                    ("first", "lookup", {"index": "not-a-number"}),
                    ("first", "submit", {"value": "edit", "device_id": "other"}),
                    ("first", "core_tool", {}),
                    ("first", "call_toolset_tool", {}),
                    ("first", "get_toolset", {}),
                ):
                    result = await client.call_tool("call_toolset_tool", {
                        "toolset": group, "tool_name": name, "arguments": args,
                    }, raise_on_error=False)
                    self.assertTrue(result.is_error, name)
                for args in ({"tool_name": "lookup"}, {"limit": 26}, {"offset": -1}, {"toolset": "missing"}):
                    result = await client.call_tool("get_toolset", args, raise_on_error=False)
                    self.assertTrue(result.is_error)
                self.assertEqual(self.events, [])
                result = await client.call_tool("call_toolset_tool", {
                    "toolset": "first", "tool_name": "submit", "arguments": {"value": "fail"},
                }, raise_on_error=False)
                self.assertTrue(result.is_error)
                self.assertEqual(self.events, ["fail"])

    async def test_permissions_follow_target_on_gateway_and_direct_calls(self):
        remote = FastMCP("remote")
        ToolsetsExtension(Toolset("first", "Remote", SampleExtension("remote", self.events))).register(remote, None)
        connections = {}
        for name, node, allowed in (
            ("host", self.node, None),
            ("remote", remote, ["get_toolset", "call_toolset_tool", "first.lookup"]),
        ):
            device = DeviceConfig(name, name, "127.0.0.1", "user", 18000, allowed_tools=allowed)
            conn = NodeConnection(device, client_factory=lambda node=node: Client(node))
            conn._install_schemas([tool.to_mcp_tool() for tool in await node.list_tools()])
            connections[name] = conn
        gateway = FastMCP("gateway", providers=[RoutedNodeProvider(connections, "host")])
        denied = {"toolset": "first", "tool_name": "submit", "arguments": {"value": "edit"}}
        with self.assertRaisesRegex(ValueError, "not allowed"):
            await connections["remote"].call("call_toolset_tool", denied)
        with patch("fastmcp.server.server.logger.exception"):
            async with Client(gateway) as client:
                page = await client.call_tool("get_toolset", {
                    "toolset": "first", "device_id": "remote", "members": ["first.lookup", "first.submit"],
                })
                self.assertEqual([x["tool_name"] for x in page.structured_content["tools"]], ["lookup"])
                call = {"toolset": "first", "tool_name": "lookup", "arguments": {"index": 1}}
                result = await client.call_tool("call_toolset_tool", {**call, "device_id": "remote"})
                self.assertEqual(result.structured_content["source"], "remote")
                result = await client.call_tool("call_toolset_tool", call)
                self.assertEqual(result.structured_content["source"], "A")
                result = await client.call_tool("call_toolset_tool", {**denied, "device_id": "remote"},
                                                raise_on_error=False)
                self.assertTrue(result.is_error)
                self.assertEqual(self.events, [])


if __name__ == "__main__":
    unittest.main()
