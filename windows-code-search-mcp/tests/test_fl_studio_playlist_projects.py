"""Opt-in local regressions. Set FL_ALIGNMENT_PROJECT_DIR to the v10-v12 folder."""

from hashlib import sha256
import os
from pathlib import Path
import tempfile
import unittest

from fastmcp import Client, FastMCP

from extensions.fl_studio import FLStudioExtension
from extensions.fl_studio.playlist import Playlist
from extensions.toolsets import Toolset, ToolsetsExtension


@unittest.skipUnless(os.getenv("FL_ALIGNMENT_PROJECT_DIR"), "requires local project snapshots")
class ProjectTests(unittest.IsolatedAsyncioTestCase):
    async def test_versions(self):
        node = FastMCP("offline")
        group = Toolset("fl_studio", "offline", FLStudioExtension())
        ToolsetsExtension(group).register(node, None)
        async with Client(node) as client:
            self.client = client
            for version in (10, 11, 12):
                with self.subTest(version=version), tempfile.TemporaryDirectory() as folder:
                    root = Path(os.environ["FL_ALIGNMENT_PROJECT_DIR"])
                    original, = root.glob(f"* v{version}.flp")
                    path = Path(folder) / original.name
                    path.write_bytes(original.read_bytes())
                    await self.check_version(version, path)
                    self.assertEqual(path.read_bytes(), original.read_bytes())

    async def call(self, path, tool, **inputs):
        response = await self.client.call_tool("call_toolset_tool", {
            "toolset": "fl_studio", "tool_name": "fl_" + tool,
            "arguments": {"path": str(path), **inputs},
        })
        return response.structured_content

    async def check_version(self, version, path):
        markers = await self.call(path, "get_time_markers")
        self.assertEqual(markers["ppq"], 96)
        rise, = [m["tick"] for m in markers["markers"] if m["name"] == "Rise"]
        self.assertEqual(rise, 55296)
        pulse, = (await self.call(path, "get_playlist_clips", query="Light - Pulse G"))["clips"]
        self.assertEqual(pulse["end_tick"], rise)
        name = "Late Harmor Organ" if version == 10 else "Pipes - Rise"
        report = await self.call(path, "get_playlist_clips", query=name)
        clip, = report["clips"]
        self.assertEqual(clip["kind"], "audio" if version == 10 else "pattern")
        self.assertEqual(clip["start_tick"], {10: 181, 11: 55536, 12: rise}[version])
        checks = dict(expected_tick=0) if version == 10 else dict(
            marker="Rise", previous_clip_id=pulse["clip_id"], silent_track=pulse["track"],
            require_first_note=True)
        result = await self.call(path, "validate_alignment", clip_id=clip["clip_id"],
                                 grid_ticks=48, **checks)
        self.assertEqual(result["aligned"], version == 12)
        issues = {i["issue"]: i for i in result["issues"]}
        if version == 10:
            self.assertEqual(issues["start_offset"]["delta_ticks"], 181)
        elif version == 11:
            self.assertEqual(issues["start_offset"]["delta_ticks"], 240)
            self.assertEqual(issues["gap"]["delta_ticks"], 240)
            self.assertIn("unexpected_layer", issues)
            self.assertNotIn("off_grid", issues)
        else:
            self.assertEqual(result["clip"]["first_note_tick"], rise)

        # Move v12 one tick early to exercise the negative case, then restore it.
        target = {10: 0, 11: rise, 12: rise - 1}[version]
        output = path.with_name("moved.flp")
        moved = await self.call(path, "move_clip_to_tick", output_path=str(output),
                                clip_id=clip["clip_id"], target_tick=target,
                                expected_start_tick=clip["start_tick"], expected_sha256=report["sha256"])
        self.assertEqual(moved["sha256"], sha256(output.read_bytes()).hexdigest())
        before, after = Playlist(path), Playlist(output)
        self.assertEqual(before.clips.keys(), after.clips.keys())
        for cid, old in before.clips.items():
            new = after.get(cid)
            self.assertEqual(old.raw[4:], new.raw[4:])
            self.assertEqual(new.start_tick, target if cid == clip["clip_id"] else old.start_tick)
        validated = await self.call(output, "validate_alignment", clip_id=clip["clip_id"],
                                    expected_tick=target)
        self.assertTrue(validated["aligned"])
        if version == 11:
            # A move cannot repair the truncated duration or remove the old layer.
            reprise = (await self.call(output, "get_playlist_clips", query="Pipes - Reprise"))["clips"][0]
            tail = await self.call(output, "validate_alignment", clip_id=clip["clip_id"],
                                   next_clip_id=reprise["clip_id"], **checks)
            remaining = {i["issue"]: i for i in tail["issues"]}
            self.assertEqual(remaining["gap"]["delta_ticks"], 240)
            self.assertIn("unexpected_layer", remaining)
        if version == 12:
            shifted = await self.call(output, "validate_alignment", clip_id=clip["clip_id"], **checks)
            self.assertFalse(shifted["aligned"])
            restored = path.with_name("restored.flp")
            await self.call(output, "move_clip_to_tick", output_path=str(restored),
                            clip_id=clip["clip_id"], target_tick=rise,
                            expected_start_tick=target, expected_sha256=moved["sha256"])
            final = await self.call(restored, "validate_alignment", clip_id=clip["clip_id"], **checks)
            self.assertTrue(final["aligned"])
        print(f"v{version} | {len(before.clips)} clips | {name} {clip['start_tick']} | "
              f"issues {list(issues)} | verified move to {target}")
