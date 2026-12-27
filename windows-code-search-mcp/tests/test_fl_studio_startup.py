"""Exercise on-demand startup through real MCP tools with a silent MIDI stub."""
import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from extensions.fl_studio import FLStudioExtension, bridge, startup
from extensions.fl_studio.locking import studio_launch


class StartupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.midi = Mock()
        self.midi.ports.return_value = {0: "Synth"}
        self.midi.trigger.side_effect = self.answer
        self.link = bridge.FLStudioBridge(settings=self.home, midi=self.midi, port="FLStudioMCP")
        self.link.hardware.mkdir(parents=True)
        self.script = self.link.hardware / bridge.CONTROLLER
        self.script.touch()
        self.apps = Mock()
        self.running = {"loopMIDI": set(), "FL Studio": set()}
        self.apps.running.side_effect = lambda app: self.running[app].copy()
        self.apps.launch.side_effect = self.start
        self.commands = []
        self.events = []
        self.enterContext(patch.object(bridge, "FLStudioBridge", return_value=self.link))
        self.enterContext(patch.object(startup, "DesktopApps", return_value=self.apps))
        self.enterContext(patch.object(startup, "POLL_INTERVAL", 0.005))
        self.enterContext(patch.object(startup, "PROBE_TIMEOUT", 0.08))
        self.enterContext(patch.dict(os.environ, FL_MCP_AUTO_START="1"))
        self.node = FastMCP("startup")
        FLStudioExtension().register(self.node, None)

    def start(self, app):
        self.assertFalse(self.running[app], f"duplicate launch of {app}")
        self.events.append(app)
        if app == "loopMIDI":
            self.running[app].add(111)
            self.midi.ports.return_value[2] = "flstudiomcp"
        else:
            self.assertIn(2, self.midi.ports.return_value)
            self.running[app].add(222)

    def answer(self, index):
        self.assertEqual(index, 2)
        command = json.loads((self.link.hardware / "mcp_command.json").read_text())
        self.commands.append(command["action"])
        if len(self.commands) <= getattr(self, "ignore", 0):
            return
        reply = {"id": command["id"], "success": True, "tempo": 130}
        (self.link.hardware / "mcp_response.json").write_text(json.dumps(reply))

    async def run_tool(self, name, **arguments):
        result = await self.node.call_tool(name, arguments)
        return result.structured_content

    async def test_two_cold_calls_launch_once_and_only_retry_handshakes(self):
        self.ignore = 1
        self.link.timeout = 0.07  # The first probe alone takes longer than the command budget.
        await asyncio.gather(self.run_tool("fl_record"), self.run_tool("fl_stop"))
        self.assertEqual(self.events, ["loopMIDI", "FL Studio"])
        self.assertEqual(self.commands[:2], ["transport.getStatus"] * 2)
        self.assertCountEqual(self.commands[2:], ["transport.record", "transport.stop"])
        self.apps.dismiss_welcome.assert_called_once_with(222)

    async def test_warm_apps_and_restarted_midi_are_reused(self):
        self.start("loopMIDI")
        self.start("FL Studio")
        await self.run_tool("fl_stop")
        await self.run_tool("fl_stop")
        self.running["loopMIDI"] = {333}
        await self.run_tool("fl_stop")
        self.assertEqual(self.commands.count("transport.getStatus"), 2)
        self.apps.launch.assert_not_called()
        self.apps.dismiss_welcome.assert_not_called()

    async def test_offline_and_passive_calls_do_not_start_apps(self):
        await self.node.list_tools()
        self.assertFalse((await self.node.get_tool("fl_get_transport_status")).annotations.readOnlyHint)
        self.assertTrue((await self.node.get_tool("fl_get_piano_roll_info")).annotations.readOnlyHint)
        self.assertFalse((await self.run_tool("fl_connection_status", auto_start=False))["connected"])
        with patch("extensions.fl_studio.tools.window.windows", return_value={"windows": []}):
            await self.run_tool("fl_get_windows", auto_start=False)
        with patch("extensions.fl_studio.tools.piano_roll.SCRIPTS", self.home):
            await self.run_tool("fl_get_piano_roll_info")
            await self.run_tool("fl_send_chord", midi_notes=[60], auto_trigger=False)
        self.assertEqual(self.apps.mock_calls, [])
        self.midi.trigger.assert_not_called()

    async def test_status_starts_apps_and_preserves_failure_details(self):
        self.script.unlink()
        status = await self.run_tool("fl_connection_status")
        self.assertFalse(status["connected"])
        self.assertIn("controller is missing", status["error"])
        self.apps.launch.assert_not_called()
        self.script.touch()
        self.assertTrue((await self.run_tool("fl_connection_status"))["connected"])

    async def test_ambiguous_port_or_process_blocks_commands(self):
        self.midi.ports.return_value = {1: "flstudiomcp", 2: "FLStudioMCP"}
        with self.assertRaisesRegex(ToolError, "Expected one MIDI output"):
            await self.run_tool("fl_record")
        self.running["FL Studio"] = {11, 12}
        with self.assertRaisesRegex(ToolError, "Multiple FL Studio"):
            await self.run_tool("fl_record")
        self.apps.launch.assert_not_called()
        self.midi.trigger.assert_not_called()

    async def test_missing_port_does_not_launch_studio(self):
        self.running["loopMIDI"] = {111}
        with patch.object(startup, "PORT_TIMEOUT", 0.02):
            status = await self.run_tool("fl_connection_status")
        self.assertIn("did not expose", status["error"])
        self.apps.launch.assert_not_called()
        self.midi.trigger.assert_not_called()

    async def test_changed_project_host_aborts_before_command(self):
        self.running["FL Studio"] = {222}

        def switch(app):
            self.start(app)
            self.running["FL Studio"] = {333}

        self.apps.launch.side_effect = switch
        with self.assertRaisesRegex(ToolError, "closed or changed"):
            await self.run_tool("fl_record")
        self.apps.launch.assert_called_once_with("loopMIDI")
        self.midi.trigger.assert_not_called()

    async def test_nonresponsive_controller_never_receives_user_action(self):
        self.ignore = 100
        with patch.object(startup, "STARTUP_TIMEOUT", .25):
            with self.assertRaisesRegex(ToolError, "did not respond"):
                await self.run_tool("fl_record")
        self.assertGreater(len(self.commands), 1)
        self.assertEqual(set(self.commands), {"transport.getStatus"})

    async def test_cancellation_while_waiting_for_port_does_not_continue(self):
        launched = Event()
        self.apps.launch.side_effect = lambda app: launched.set()
        request = asyncio.create_task(self.run_tool("fl_record"))
        self.assertTrue(await asyncio.to_thread(launched.wait, 2))
        request.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await request
        self.midi.ports.return_value[2] = "FLStudioMCP"
        await asyncio.sleep(.03)
        self.apps.launch.assert_called_once_with("loopMIDI")
        self.midi.trigger.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows launch mutex")
    async def test_render_and_live_startup_are_mutually_exclusive(self):
        with studio_launch():
            with self.assertRaisesRegex(ToolError, "rendering"):
                await self.run_tool("fl_record")
        self.apps.launch.assert_not_called()

    async def test_global_opt_out(self):
        self.node = FastMCP("opt-out")
        with patch.dict(os.environ, FL_MCP_AUTO_START="0"):
            FLStudioExtension().register(self.node, None)
        self.assertFalse((await self.run_tool("fl_connection_status"))["connected"])
        self.assertEqual(self.apps.mock_calls, [])


if __name__ == "__main__":
    unittest.main()
