"""Exercise gateway cancellation with real MCP sessions and a simulated desktop."""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import bootstrap  # noqa: F401
from fastmcp import FastMCP
import httpx

from distributed.health import register_node_health
from distributed.node_connection import VerifiedNodeClient
from windows_mcp.tools import shell


class FakeDesktop:
    def __init__(self):
        self.started = {name: threading.Event() for name in ("one", "two")}
        self.cancel = {}
        self.release = threading.Event()

    def execute_command(self, command, timeout, cancel_event):
        self.cancel[command] = cancel_event
        self.started[command].set()
        while not self.release.wait(0.01):
            if cancel_event.is_set():
                return "cancelled", 1
        return "complete", 0


class ShellCancellationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.object(shell, "_ACTIVE_SHELL_REQUESTS", {}))
        self.node = FastMCP("test-node")
        register_node_health(
            self.node,
            SimpleNamespace(config=SimpleNamespace(device_id="test"), auto_indexer=None),
        )
        self.desktop = FakeDesktop()
        shell.register(self.node, get_desktop=lambda: self.desktop, get_analytics=lambda: None)
        self.addCleanup(self.desktop.release.set)

    def client(self, callback):
        return VerifiedNodeClient(
            self.node, expected_device="test", health_timeout=5, cancellation_callback=callback
        )

    async def test_two_sessions_cancel_only_the_intended_shell(self):
        posted = []
        status = []
        transport = httpx.ASGITransport(app=self.node.http_app())

        async def cancel(token, reason):
            posted.append(token)
            result = await http.post("/__cancel_request", json={"request_id": token})
            status.append((result.status_code, result.json()["cancelled"]))

        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http, \
                self.client(cancel) as first, self.client(cancel) as second:
            # Each session follows exactly the same initialize + node_health sequence.
            meta = {"windows-mcp/shell-cancel-token": "0" * 32}
            tasks = [
                asyncio.create_task(client.call_tool_mcp("PowerShell", {"command": name}, meta=meta))
                for client, name in ((first, "one"), (second, "two"))
            ]
            try:
                for event in self.desktop.started.values():
                    self.assertTrue(await asyncio.to_thread(event.wait, 3))
                active = dict(shell._ACTIVE_SHELL_REQUESTS)
                self.assertEqual(len(active), 2)
                self.assertNotIn("0" * 32, active)
                self.assertTrue(all(shell.is_shell_cancel_token(key) for key in active))

                invalid = await http.post("/__cancel_request", json={"request_id": "3"})
                self.assertEqual(invalid.status_code, 400)
                tasks[0].cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await tasks[0]
                self.assertEqual(len(posted), 1)
                self.assertIs(active[posted[0]], self.desktop.cancel["one"])
                self.assertEqual(status, [(200, True)])
                self.assertTrue(self.desktop.cancel["one"].is_set())
                self.assertFalse(self.desktop.cancel["two"].is_set())
                self.assertFalse(tasks[1].done())
            finally:
                self.desktop.release.set()
                await asyncio.gather(*tasks, return_exceptions=True)
        self.assertEqual(shell._ACTIVE_SHELL_REQUESTS, {})

    async def test_cancelled_toolset_never_signals_a_shell(self):
        started, release = asyncio.Event(), asyncio.Event()
        handler = self.enterContext(patch.object(shell, "cancel_shell_request"))
        replies = []

        async def callback(token, reason):
            transport = httpx.ASGITransport(app=self.node.http_app())
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
                result = await http.post("/__cancel_request", json={"request_id": token})
                replies.append(result.json())

        @self.node.tool()
        async def call_toolset_tool() -> str:
            started.set()
            await release.wait()
            return "done"

        async with self.client(callback) as client:
            task = asyncio.create_task(client.call_tool_mcp("call_toolset_tool", {}))
            try:
                await asyncio.wait_for(started.wait(), 3)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            finally:
                release.set()
        self.assertEqual(len(replies), 1)
        self.assertTrue(replies[0]["request_id"].startswith("toolset-"))
        handler.assert_not_called()

    def test_duplicate_does_not_overwrite_original(self):
        token = "a" * 32
        original = threading.Event()
        shell._register_shell_request(token, original)
        with self.assertRaises(ValueError):
            shell._register_shell_request(token, threading.Event())
        self.assertTrue(shell.cancel_shell_request(token))
        self.assertTrue(original.is_set())
