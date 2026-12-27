"""Verify queued FL edits cannot outlive cancellation over stateless HTTP."""

from __future__ import annotations

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import bootstrap  # noqa: F401
from fastmcp import FastMCP

from distributed.health import register_node_health
from distributed.node_connection import NodeConnection
from distributed.tests.test_distribution import HttpNode, device
from extensions.fl_studio import FLStudioExtension, locking, registry
from extensions.sync import SyncExtension
from extensions.toolsets import Toolset, ToolsetsExtension


class BlockingBridge:
    def __init__(self):
        self.actions = []
        self.started = Event()
        self.release = Event()

    def send_command(self, action, params=None):
        self.actions.append(action)
        self.started.set()
        if not self.release.wait(8):
            raise TimeoutError("Test did not release bridge")
        return {"success": True}


class ToolsetCancellationTests(unittest.IsolatedAsyncioTestCase):
    async def test_gateway_cancellation_reaches_the_fl_queue(self):
        await self._run_queue_case(nested=False)

    async def test_sync_cancellation_reaches_the_fl_queue(self):
        await self._run_queue_case(nested=True)

    async def _run_queue_case(self, nested):
        bridge = BlockingBridge()
        root = Path(self.enterContext(TemporaryDirectory()))
        bridge.hardware = root / "FL Studio/Settings/Hardware/FLStudioMCP"
        # Use the existing loopback HTTP test harness with the production routes.
        node = HttpNode("alpha")
        node.mcp = FastMCP("test")
        register_node_health(
            node.mcp,
            SimpleNamespace(config=SimpleNamespace(device_id="alpha"), auto_indexer=None),
        )
        group = Toolset("fl_studio", "offline", FLStudioExtension(bridge))
        ToolsetsExtension(group, Toolset("sync", "offline", SyncExtension())).register(node.mcp, None)
        await node.start()
        self.addAsyncCleanup(node.stop)
        connection = NodeConnection(device("alpha", node.port, transport="local"))
        self.addAsyncCleanup(connection.stop)

        async def send(name):
            async with connection.client() as client:
                call = {"toolset": "fl_studio", "tool_name": name}
                if nested and name == "fl_record":
                    call = {"toolset": "sync", "tool_name": "RunParallel", "arguments": {"actions": [call]}}
                return await client.call_tool("call_toolset_tool", call)

        first = asyncio.create_task(send("fl_stop"))
        try:
            self.assertTrue(await asyncio.to_thread(bridge.started.wait, 4))
            queued = asyncio.Event()

            def observe():
                queued.set()
                return locking.Dispatch()

            with patch.object(registry, "Dispatch", observe):
                second = asyncio.create_task(send("fl_record"))
                await asyncio.wait_for(queued.wait(), 4)
                second.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await second
        finally:
            bridge.release.set()
            await first
        await send("fl_stop")
        self.assertEqual(bridge.actions, ["transport.stop", "transport.stop"])
