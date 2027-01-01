"""Exercise the real FastMCP registry, routed calls and installed FL controller offline."""

import asyncio
import json
from pathlib import Path
import runpy
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from fastmcp import Client, FastMCP

from distributed.models import DeviceConfig
from distributed.node_connection import NodeConnection
from distributed.routed_provider import RoutedNodeProvider
from extensions.fl_studio import FLStudioExtension
from extensions.fl_studio.bridge import FLStudioBridge
from extensions.fl_studio.install import install
from extensions.toolsets import Toolset, ToolsetsExtension


def load_controller(settings: Path):
    hardware = settings / "Hardware/FLStudioMCP"
    modules = {name: Mock() for name in ("channels", "midi", "mixer", "patterns", "playlist",
                                         "plugins", "transport")}
    modules["transport"].getSongPosHint.return_value = "1:01"
    modules["transport"].getLoopMode.return_value = 1
    modules["mixer"].getCurrentTempo.return_value = 121000
    modules["mixer"].getTrackPan.side_effect = lambda index: -0.5
    modules["channels"].getGridBit.side_effect = lambda index, step, use_global: step % 2
    modules["plugins"].getPluginName.return_value = "Test synth"
    modules["patterns"].patternCount.return_value = 1
    modules["patterns"].getPatternName.return_value = "Pattern 1"
    modules["patterns"].getPatternColor.return_value = 0x444444
    with patch.dict(sys.modules, modules), patch.object(sys, "path", [str(hardware), *sys.path]):
        with patch.object(Path, "home", return_value=settings.parents[3]):
            script = runpy.run_path(str(hardware / "device_FLStudioMCP.py"))
    return script, modules


class FLStudioTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.settings = Path(tmp.name) / "Documents/Image-Line/FL Studio/Settings"
        self.settings.mkdir(parents=True)
        install(self.settings)
        self.script, self.api = load_controller(self.settings)
        self.midi = Mock()
        self.midi.ports.return_value = {0: "Microsoft GS Wavetable Synth", 1: "FLStudioMCP"}
        self.midi.trigger.side_effect = self.trigger
        self.bridge = FLStudioBridge(settings=self.settings, midi=self.midi, timeout=0.25)
        self.node = FastMCP("node")
        FLStudioExtension(self.bridge).register(self.node, None)

    def trigger(self, index):
        self.assertEqual(index, 1)
        event = SimpleNamespace(midiId=0x90, data1=127, data2=127, handled=False)
        self.script["OnMidiMsg"](event)
        self.assertTrue(event.handled)

    def test_install_is_idempotent_and_protects_existing_files(self):
        install(self.settings)
        self.bridge.piano_script.write_text("custom")
        with self.assertRaises(FileExistsError):
            install(self.settings)
        self.assertEqual(self.bridge.piano_script.read_text(), "custom")

    def test_piano_target_tracks_project_channel_pattern_and_shutdown(self):
        channels, patterns = self.api["channels"], self.api["patterns"]
        channels.channelNumber.return_value = 2
        channels.getChannelName.return_value = "Lead"
        patterns.patternNumber.return_value = 1
        self.script["OnInit"]()
        target_file = self.bridge.hardware / "mcp_piano_target.json"

        def current():
            return json.loads(target_file.read_text(encoding="utf-8"))

        ui = Mock()
        with patch.dict(sys.modules, ui=ui):
            ui.getFocused.return_value = 0
            with self.assertRaisesRegex(RuntimeError, "Focus the intended"):
                self.bridge.send_command("piano.getTarget")
            ui.getFocused.return_value = 1
            first = self.bridge.send_command("piano.getTarget")["target"]
            ui.getFocused.assert_called_with(3)
        self.assertEqual(current(), first)
        self.assertEqual((first["channel"], first["pattern"]), (2, 1))
        with patch.object(Path, "write_text") as write:
            self.script["OnIdle"]()
            write.assert_not_called()
        channels.channelNumber.return_value = 3
        self.script["OnRefresh"](0)
        self.assertEqual(current()["channel"], 3)
        patterns.patternNumber.return_value = 2
        self.script["OnIdle"]()
        self.assertEqual(current()["pattern"], 2)
        self.script["OnProjectLoad"](0)
        self.assertIsNone(current())
        self.script["OnProjectLoad"](100)
        self.assertNotEqual(current()["project"], first["project"])
        self.script["OnDeInit"]()
        self.assertIsNone(current())

    async def test_routing_and_schemas(self):
        device = DeviceConfig("host", "FL host", "127.0.0.1", "user", 18000, transport="local")
        node = FastMCP("toolset-node")
        ToolsetsExtension(Toolset("fl_studio", "FL Studio", FLStudioExtension(self.bridge))).register(node, None)
        connection = NodeConnection(device, client_factory=lambda: Client(node))
        connection._install_schemas([t.to_mcp_tool() for t in await node.list_tools()])
        provider = RoutedNodeProvider({"host": connection}, "host")
        gateway = FastMCP("gateway", providers=[provider])
        async with Client(gateway) as client:
            catalog = {t.name: t for t in await client.list_tools()}
            self.assertEqual(set(catalog), {"get_toolset", "call_toolset_tool"})
            self.assertTrue(all("device_id" in t.inputSchema["properties"] for t in catalog.values()))
            self.assertTrue(catalog["get_toolset"].annotations.readOnlyHint)
            self.assertFalse(catalog["call_toolset_tool"].annotations.readOnlyHint)
            self.assertFalse(catalog["call_toolset_tool"].annotations.idempotentHint)

            async def discover(**kwargs):
                return (await client.call_tool("get_toolset", {"toolset": "fl_studio", **kwargs})).structured_content

            root = await client.call_tool("get_toolset", {})
            self.assertEqual(root.structured_content["toolsets"][0]["tool_count"], 89)
            names = []
            offset = 0
            while offset is not None:
                page = await discover(offset=offset)
                names.extend(t["tool_name"] for t in page["tools"])
                offset = page["next_offset"]
            self.assertEqual(names, sorted(t.name for t in await self.node.list_tools()))
            self.assertTrue((await discover(tool_name="fl_get_transport_status"))["annotations"]["readOnlyHint"])
            self.assertTrue((await discover(tool_name="fl_clear_piano_roll"))["annotations"]["destructiveHint"])
            schema = await discover(tool_name="fl_set_track_pan")
            self.assertEqual(schema["inputSchema"]["required"], ["track", "pan"])
            self.midi.trigger.assert_not_called()
            status = await client.call_tool("call_toolset_tool", {
                "toolset": "fl_studio", "tool_name": "fl_connection_status", "device_id": "host",
            })
            self.assertTrue(status.structured_content["connected"])
            transport = await client.call_tool("call_toolset_tool", {
                "toolset": "fl_studio", "tool_name": "fl_get_transport_status",
            })
            self.assertEqual(transport.structured_content["tempo"], 121)
            await client.call_tool("call_toolset_tool", {
                "toolset": "fl_studio", "tool_name": "fl_set_track_pan", "arguments": {"track": 3, "pan": -0.5},
            })
            self.api["mixer"].setTrackPan.assert_called_once_with(3, -0.5)

    async def test_controller_dispatch(self):
        async with Client(self.node) as client:
            result = await client.call_tool("fl_get_step_sequence", {"channel": 1, "steps": 4})
            self.assertEqual(result.data, [False, True, False, True])
            result = await client.call_tool("fl_get_plugin_name", {"index": 2})
            self.assertEqual(result.data, "Test synth")
            result = await client.call_tool("fl_get_patterns", {})
            self.assertEqual(result.structured_content["patterns"][0]["name"], "Pattern 1")
            await client.call_tool("fl_set_playlist_track",
                                   {"track": 1, "name": "Bass", "red": 12, "green": 0, "blue": 1})
            self.api["playlist"].setTrackColor.assert_called_once_with(1, 0x0C0001)

    async def test_transport_units(self):
        transport = self.api["transport"]
        transport.getSongLength.side_effect = {0: 5000, 1: 5, 2: 960}.__getitem__
        async with Client(self.node) as client:
            length = await client.call_tool("fl_get_song_length", {})
            self.assertEqual(length.structured_content, {"ticks": 960, "seconds": 5, "milliseconds": 5000})
            for mode in range(4):
                await client.call_tool("fl_set_song_position", {"mode": mode, "position": 0.5})
                transport.setSongPos.assert_called_with(0.5, mode - 1)

    def test_never_fall_back_to_synth_or_ambiguous_output(self):
        for ports in ({}, {0: "Microsoft GS Wavetable Synth"}, {0: "FLStudioMCP", 1: "flstudiomcp"}):
            self.midi.ports.return_value = ports
            self.assertFalse(self.bridge.status()["connected"])
            with self.assertRaisesRegex(RuntimeError, "Expected one MIDI output"):
                self.bridge.send_command("transport.start")
        self.midi.trigger.assert_not_called()

    def test_no_stale_response_or_automatic_retry(self):
        self.midi.trigger.side_effect = None
        self.bridge.timeout = 0.03
        response = self.bridge.hardware / "mcp_response.json"
        response.write_text(json.dumps({"id": "stale", "success": True}))
        with self.assertRaisesRegex(RuntimeError, "No reply"):
            self.bridge.send_command("transport.record")
        self.midi.trigger.assert_called_once()
        self.assertFalse((self.bridge.hardware / "mcp_command.json").exists())

    def test_reject_expired_edits_and_consume_once(self):
        command = self.bridge.hardware / "mcp_command.json"
        command.write_text(json.dumps({"id": "a", "action": "transport.record", "params": {},
                                       "expires": time.time() - 1}))
        self.trigger(1)
        self.api["transport"].record.assert_not_called()
        self.bridge.send_command("transport.record")
        self.trigger(1)
        self.api["transport"].record.assert_called_once()

    def test_fl_error_surfaces(self):
        self.api["transport"].stop.side_effect = RuntimeError("controller failure")
        with self.assertRaisesRegex(RuntimeError, "controller failure"):
            self.bridge.send_command("transport.stop")

    async def test_concurrent_calls_serialize(self):
        original = self.midi.trigger.side_effect

        def delayed(index):
            time.sleep(0.015)
            original(index)

        self.midi.trigger.side_effect = delayed
        async with Client(self.node) as client:
            await asyncio.gather(*(client.call_tool("fl_set_track_pan", {"track": i, "pan": -0.5})
                                   for i in range(4)))
        calls = self.api["mixer"].setTrackPan.call_args_list
        self.assertEqual(sorted(c.args[0] for c in calls), [0, 1, 2, 3])


if __name__ == "__main__":
    unittest.main()
