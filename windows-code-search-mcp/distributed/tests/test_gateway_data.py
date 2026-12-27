"""Regression tests for paging, truncation signals and schema-cache policy changes."""

from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools.tool import ToolResult
from mcp.types import Tool

from distributed.models import DeviceConfig
from distributed.node_connection import NodeConnection
from distributed.routed_provider import RoutedNodeProvider
from distributed.schema_cache import NodeSchemaCache
from extensions.fl_studio import FLStudioExtension
from extensions.fl_studio.tools import piano_roll
from extensions.toolsets import Toolset, ToolsetsExtension


class GatewayDataTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.device = DeviceConfig("host", "Test host", "127.0.0.1", "local", 18000, transport="local")
        self.directory = Path(self.enterContext(TemporaryDirectory()))

    async def test_all_notes_survive_gateway_paging(self):
        notes = [
            {"midi": i, "number": i, "velocity": 0.8, "time_ticks": i * 96, "time": i,
             "duration": 1, "length_ticks": 96, "selected": False, "fcut": 0.5, "fres": 0.5,
             "muted": False, "release": 0.5, "repeats": 0, "pan": 0.5, "group": 0, "color": 0,
             "slide": False, "porta": False, "pitchofs": 0}
            for i in range(100)
        ]
        state = {"notes": notes, "noteCount": len(notes), "ppq": 96, "snapshot_id": "test"}
        self.assertGreater(len(json.dumps(state)), 24_000)
        self.enterContext(patch.object(piano_roll, "SCRIPTS", self.directory))
        (self.directory / piano_roll.STATE).write_text(json.dumps(state))
        node = FastMCP("node")
        ToolsetsExtension(Toolset("fl_studio", "FL Studio", FLStudioExtension())).register(node, None)
        connection = NodeConnection(self.device, client_factory=lambda: Client(node))
        connection.max_result_chars = 24_000
        connection._install_schemas([tool.to_mcp_tool() for tool in await node.list_tools()])
        gateway = FastMCP("gateway", providers=[RoutedNodeProvider({"host": connection}, "host")])
        async with Client(gateway) as client:
            async def read(**arguments):
                result = await client.call_tool("call_toolset_tool", {
                    "toolset": "fl_studio", "tool_name": "fl_get_piano_roll_state", "arguments": arguments,
                })
                return result.structured_content

            result = []
            page = await read()
            for _ in range(5):
                self.assertEqual(page["noteCount"], 100)
                self.assertEqual(page["returned"], len(page["notes"]))
                result.extend(note["midi"] for note in page["notes"])
                if page["next_offset"] is None:
                    break
                page = await read(snapshot_id=page["snapshot_id"], offset=page["next_offset"])
            self.assertEqual(result, list(range(100)))
            connection.max_result_chars = 4_000
            with self.assertRaisesRegex(ToolError, "smaller limit"):
                await read()
            self.assertEqual((await read(limit=3))["next_offset"], 3)

    def test_other_large_results_signal_truncation(self):
        node = NodeConnection(self.device)
        node.max_result_chars = 4_000
        response = ToolResult(structured_content={"rows": ["x" * 500] * 70}, meta={"source": "node"})
        bounded = node.clamp_tool_result(response)
        self.assertTrue(bounded.meta["windows-mcp/truncated"]["structured"])
        self.assertEqual(bounded.meta["source"], "node")
        self.assertNotIn("windows-mcp/truncated", response.meta)

    async def test_policy_is_reapplied_to_complete_cached_schemas(self):
        cache = NodeSchemaCache(self.directory / "cache.json")
        identity = {"device_id": "host", "tool_contract": "unchanged"}
        names = ["PowerShell", "get_toolset", "call_toolset_tool"]
        tools = [Tool(name=name, inputSchema={"type": "object"}) for name in names]
        narrow = replace(self.device, allowed_tools=["PowerShell"])
        original = NodeConnection(narrow, schema_cache=cache)
        original._fetch_health = AsyncMock(return_value=identity)
        original._fetch_schemas = AsyncMock(return_value=(identity, tools))
        await original.refresh()
        self.assertEqual(original.status.advertised_tools, ["PowerShell"])
        expanded = replace(self.device, allowed_tools=names + ["fl_studio.fl_connection_status"])
        restored = NodeConnection(expanded, schema_cache=cache)
        restored._fetch_health = AsyncMock(return_value=identity)
        restored._fetch_schemas = AsyncMock(side_effect=AssertionError("No network refresh needed"))
        await restored.check_health()
        restored._fetch_schemas.assert_not_called()
        self.assertEqual(restored.status.advertised_tools, sorted(names))
        locked = NodeConnection(narrow, schema_cache=cache)
        self.assertEqual(locked.status.advertised_tools, ["PowerShell"])
        self.assertIsNone(await locked.get_tool("call_toolset_tool"))

    def test_old_filtered_cache_is_invalidated(self):
        path = self.directory / "old.json"
        path.write_text(json.dumps({"version": 1, "devices": {"host": {
            "identity": {"device_id": "host"}, "tool_contract": "unchanged", "tools": [],
        }}}))
        self.assertIsNone(NodeSchemaCache(path).load("host"))
