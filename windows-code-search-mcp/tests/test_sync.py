"""End-to-end sync plans using only in-memory FastMCP test tools."""
import asyncio
import time
import unittest
from unittest.mock import patch

import bootstrap  # noqa: F401
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools.tool import ToolResult
from mcp.types import ImageContent

from extensions.sync import SyncExtension
from extensions.toolsets import Toolset, ToolsetsExtension
from session_context import set_current_chat_session_id


class SampleExtension:
    def register(self, server, context):
        @server.tool()
        async def sample(value: int) -> dict:
            return {"received": value}

        @server.tool(output_schema=None)
        async def image() -> ToolResult:
            return ToolResult(content=[ImageContent(type="image", data="YQ==", mimeType="image/png")],
                              structured_content={"pixel": 1})


class SyncTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.events = []
        self.node = FastMCP("test")
        self.ext = SyncExtension()
        groups = ToolsetsExtension(Toolset("sync", "schedule", self.ext),
                                   Toolset("sample", "target", SampleExtension()))
        groups.register(self.node, None)
        self.barrier = asyncio.Event()

        @self.node.tool()
        async def work(name: str, wait: bool = False) -> dict:
            self.events.append(name)
            if len(self.events) == 2:
                self.barrier.set()
            if wait:
                await asyncio.wait_for(self.barrier.wait(), timeout=2)
            if name == "raise":
                raise ToolError("failed")
            if name == "reject":
                return {"status": "blocked"}
            return {"echo": name}

    async def call(self, name, **args):
        return await self.node.call_tool("call_toolset_tool", {
            "toolset": "sync", "tool_name": name, "arguments": args})

    def action(self, name="test", **extra):
        return {"tool_name": "work", "arguments": {"name": name}, **extra}

    async def test_real_concurrency_and_images(self):
        calls = [{**self.action(), "arguments": {"name": n, "wait": True}} for n in ("a", "b")]
        calls.append({"toolset": "sample", "tool_name": "image"})
        async with Client(self.node) as client:
            resp = await client.call_tool("call_toolset_tool", {
                "toolset": "sync", "tool_name": "RunParallel", "arguments": {"actions": calls}})
        rows = resp.structured_content["actions"]
        self.assertEqual([r["status"] for r in rows], ["returned"]*3)
        self.assertLess(max(r["dispatch_ns"] for r in rows[:2]), min(r["end_ns"] for r in rows[:2]))
        self.assertEqual(resp.content[1].type, "image")
        self.assertEqual(rows[2]["media_indices"], [0])

    async def test_schedule_and_dependency(self):
        a = self.action()
        b = {"toolset": "sample", "tool_name": "sample", "arguments": {"value": 42},
             "after": [0], "offset_ms": 20}
        t = time.perf_counter_ns()
        response = await self.call("RunSynchronized", actions=[a, b], lead_ms=20)
        first, second = response.structured_content["actions"]
        self.assertGreaterEqual(first["dispatch_ns"], t + 20_000_000)
        self.assertGreaterEqual(second["dispatch_ns"], first["end_ns"] + 20_000_000)
        self.assertEqual(second["result"], {"received": 42})

    async def test_reject_entire_plan_before_dispatch(self):
        invalid = [
            {"tool_name": "missing"}, {"tool_name": "work"},
            {"toolset": "sample", "tool_name": "sample", "arguments": {"value": 3.0}},
            {"tool_name": "work", "arguments": {"name": False}},
            {"tool_name": "work", "arguments": {"name": "x", "typo": True}},
            self.action(after=[1]), self.action(after=[-1]), self.action(after=[0, 0]),
            self.action(offset_ms=60_000), self.action(toolset="sync"),
            self.action(device_id="remote"), {"tool_name": "call_toolset_tool"},
            {"tool_name": "get_toolset"}, {"tool_name": "node_health"},
            {"tool_name": "work", "arguments": {"device_id": "x", "name": "wrong"}},
            {"toolset": "sample", "tool_name": "work", "arguments": {"name": "wrong"}},
        ]
        with patch("fastmcp.server.server.logger.exception"):
            for item in invalid:
                with self.subTest(item=item), self.assertRaises(Exception):
                    await self.call("RunSynchronized", actions=[self.action(), item])
            for items in ([], [self.action()]*9):
                with self.assertRaises(Exception):
                    await self.call("RunParallel", actions=items)
        self.assertEqual(self.events, [])

    async def test_no_retries_and_skip_failures(self):
        with patch("fastmcp.server.server.logger.exception"):
            result = await self.call("RunSynchronized", lead_ms=0, actions=[
                self.action("raise"), self.action("reject"), self.action("dependent", after=[0]),
                self.action("dependent2", after=[1]), self.action("independent")])
        self.assertEqual([a["status"] for a in result.structured_content["actions"]],
                         ["error", "reported_failure", "skipped", "skipped", "returned"])
        self.assertCountEqual(self.events, ["raise", "reject", "independent"])

    async def test_core_tool_failure_skips_dependent_action(self):
        @self.node.tool()
        async def FileSystem() -> str:
            return "Error: Path not found: missing"

        @self.node.tool()
        async def PowerShell() -> str:
            return "Response: exit\\nStatus Code: 1"

        for name in ["PowerShell", "FileSystem"]:
            result = await self.call("RunSynchronized", lead_ms=0, actions=[
                {"tool_name": name}, self.action(after=[0])])
            self.assertEqual([a["status"] for a in result.structured_content["actions"]],
                             ["reported_failure", "skipped"])
        self.assertFalse(self.events)

    async def test_readiness_and_error_results_block_dependents(self):
        @self.node.tool()
        def check_state(flag: str) -> dict:
            return {flag: "unavailable" if flag == "error" else False}

        @self.node.tool()
        def replace_range_or_anchor() -> str:
            return '{"status":"error","error":"changed"}'

        @self.node.tool()
        def FileSystem() -> str:
            # Arbitrary JSON file contents are data, not a control message.
            return '{"status":"error"}'

        for flag in ("ready", "connected", "error"):
            reply = await self.call("RunSynchronized", lead_ms=0, actions=[
                {"tool_name": "check_state", "arguments": {"flag": flag}},
                self.action(after=[0])])
            self.assertEqual([r["status"] for r in reply.structured_content["actions"]],
                             ["reported_failure", "skipped"])
        reply = await self.call("RunSynchronized", lead_ms=0, actions=[
            {"tool_name": "replace_range_or_anchor"}, self.action(after=[0]),
            {"tool_name": "FileSystem"}, self.action("read", after=[2])])
        self.assertEqual([r["status"] for r in reply.structured_content["actions"]],
                         ["reported_failure", "skipped", "returned", "returned"])
        self.assertEqual(self.events, ["read"])

    async def test_child_cancellation_is_reported(self):
        @self.node.tool()
        async def child_cancel():
            raise asyncio.CancelledError()

        response = await self.call("RunSynchronized", lead_ms=0, actions=[
            {"tool_name": "child_cancel"}, self.action(after=[0]), self.action("independent")])
        self.assertEqual([a["status"] for a in response.structured_content["actions"]],
                         ["cancelled", "skipped", "returned"])
        self.assertEqual(self.events, ["independent"])

    async def test_cancellation_prevents_pending_dispatch(self):
        task = asyncio.create_task(self.call("RunSynchronized", lead_ms=0, actions=[
            self.action("initial"), self.action("delayed", after=[0], offset_ms=400)]))
        async with asyncio.timeout(3):
            while not self.events:
                await asyncio.sleep(.005)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        await asyncio.sleep(.45)
        self.assertEqual(self.events, ["initial"])

    async def test_report_is_session_bound_and_omits_payload(self):
        set_current_chat_session_id("chat-a")
        result = await self.call("ScheduleAction", action=self.action("sensitive"), delay_ms=10)
        key = result.structured_content["run_id"]
        report = (await self.call("GetTimingReport", run_id=key)).structured_content
        self.assertNotIn("sensitive", str(report))
        self.assertIn("dispatch_ns", report["actions"][0])
        set_current_chat_session_id("chat-b")
        with self.assertRaises(ToolError):
            self.ext.runner.report(key)
        set_current_chat_session_id("chat-a")
        with patch("extensions.sync.runner.time.monotonic", return_value=time.monotonic()+900):
            with self.assertRaises(ToolError):
                self.ext.runner.report(key)
