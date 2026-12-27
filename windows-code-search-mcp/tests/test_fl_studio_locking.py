"""Exercise cancellation and shared controller files with a temporary, silent bridge."""

import asyncio
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import time
import unittest
from unittest.mock import Mock, patch

from fastmcp import FastMCP

from extensions.fl_studio import FLStudioExtension, locking, registry
from extensions.fl_studio.bridge import CONTROLLER, FLStudioBridge
from extensions.toolsets import Toolset, ToolsetsExtension


class LockingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.settings = Path(temp.name)
        self.midi = Mock()
        self.midi.ports.return_value = {0: "test"}
        self.bridge = FLStudioBridge(settings=self.settings, midi=self.midi, port="test", timeout=3)
        self.bridge.hardware.mkdir(parents=True)
        (self.bridge.hardware / CONTROLLER).touch()
        self.command = self.bridge.hardware / "mcp_command.json"
        self.response = self.bridge.hardware / "mcp_response.json"
        self.actions = []
        self.midi.trigger.side_effect = self.answer

    def answer(self, index):
        request = json.loads(self.command.read_text())
        self.actions.append(request["action"])
        self.response.write_text(json.dumps({"id": request["id"], "success": True}))

    def make_node(self):
        self.node = FastMCP("locking-test")
        group = Toolset("fl_studio", "offline", FLStudioExtension(self.bridge))
        ToolsetsExtension(group).register(self.node, None)

    def call(self, name):
        return self.node.call_tool(
            "call_toolset_tool", {"toolset": "fl_studio", "tool_name": name}, run_middleware=False
        )

    async def test_cancel_in_local_queue_never_dispatches(self):
        self.make_node()
        started, release = Event(), Event()

        def block(index):
            started.set()
            if not release.wait(3):
                raise TimeoutError("test failed to release the first request")
            self.answer(index)

        self.midi.trigger.side_effect = block
        first = asyncio.create_task(self.call("fl_stop"))
        try:
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            queued = asyncio.Event()

            def observe():
                queued.set()
                return locking.Dispatch()

            with patch.object(registry, "Dispatch", observe):
                second = asyncio.create_task(self.call("fl_record"))
                await asyncio.wait_for(queued.wait(), 2)
                second.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await second
        finally:
            release.set()
            await first
        await self.call("fl_stop")
        self.assertEqual(self.actions, ["transport.stop", "transport.stop"])

    async def test_cancel_while_waiting_for_controller_lock(self):
        self.make_node()
        waiting = Event()
        attempt = locking._try_lock

        def observe(stream):
            waiting.set()
            attempt(stream)

        owner = locking.Dispatch()
        with locking.controller_lock(self.bridge.hardware, owner, time.monotonic() + 3):
            with patch.object(locking, "_try_lock", observe):
                work = asyncio.create_task(self.call("fl_record"))
                self.assertTrue(await asyncio.to_thread(waiting.wait, 2))
                work.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await work
        # The next request waits for any surviving worker to exit.
        await self.call("fl_stop")
        self.assertEqual(self.actions, ["transport.stop"])

    def test_other_process_cannot_replace_command_during_exchange(self):
        # The child uses the same settings directory and a fake port, never WinMM.
        child = """
import sys
from pathlib import Path
from unittest.mock import Mock
from extensions.fl_studio.bridge import FLStudioBridge
midi = Mock()
midi.ports.return_value = {0: "test"}
bridge = FLStudioBridge(settings=Path(sys.argv[1]), midi=midi, port="test", timeout=0.08)
try:
    bridge.send_command("transport.record")
except TimeoutError:
    midi.trigger.assert_not_called()
else:
    raise AssertionError("unexpected dispatch")
"""

        def contend(index):
            original = self.command.read_bytes()
            child_result = subprocess.run(
                [sys.executable, "-B", "-c", child, str(self.settings)],
                cwd=Path(__file__).resolve().parents[1], text=True, capture_output=True, timeout=8,
            )
            self.assertEqual(child_result.returncode, 0, child_result.stderr)
            self.assertEqual(self.command.read_bytes(), original)
            self.answer(index)

        self.bridge.timeout = 10
        self.midi.trigger.side_effect = contend
        self.bridge.send_command("transport.stop")
        self.assertEqual(self.actions, ["transport.stop"])

    def test_elapsed_queue_time_counts_against_bridge_timeout(self):
        self.bridge.timeout = 0.1
        dispatch = locking.Dispatch()
        dispatch.started -= 0.2
        with self.assertRaisesRegex(TimeoutError, "expired before dispatch"):
            dispatch.invoke(self.bridge.send_command, ("transport.record",), {})
        self.midi.trigger.assert_not_called()
        self.assertFalse(self.command.exists())

    def test_late_cleanup_preserves_fresh_command(self):
        foreign = json.dumps({"id": "another-owner"})
        self.bridge.timeout = 0.08
        self.midi.trigger.side_effect = lambda index: self.command.write_text(foreign)
        with self.assertRaisesRegex(RuntimeError, "No reply"):
            self.bridge.send_command("transport.stop")
        self.assertEqual(self.command.read_text(), foreign)


if __name__ == "__main__":
    unittest.main()
