"""Test the recording toolset with synthetic pixels and temporary files only."""
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import time
import unittest
from unittest.mock import patch

import bootstrap  # noqa: F401
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from PIL import Image

from extensions.recording import RecordingExtension
from extensions.recording.avi import read_jpeg
from extensions.recording.service import Recorder, select_frame
from extensions.recording.session import RESERVE_BYTES
from extensions.sync import SyncExtension
from extensions.toolsets import Toolset, ToolsetsExtension
from session_context import set_current_chat_session_id


class ColorSource:
    def __init__(self, **options):
        self.options = options
        self.color = "blue"
        self.delay = 0
        self.fail = False
        self.closed = Event()

    def __enter__(self):
        return self

    def grab(self):
        if self.fail:
            raise RuntimeError("source gone")
        time.sleep(self.delay)
        return Image.new("RGB", (160, 90), self.color)

    def __exit__(self, *args):
        self.closed.set()


class RecordingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict("os.environ", {"MCP_RECORDING_DIR": str(self.root)}))
        self.enterContext(patch("fastmcp.server.server.logger.exception"))
        self.source = ColorSource()
        self.recorder = Recorder(factory=lambda **options: self.source)
        self.node = FastMCP("recording-test")
        groups = ToolsetsExtension(
            Toolset("recording", "video", RecordingExtension(self.recorder)),
            Toolset("sync", "timing", SyncExtension()),
        )
        groups.register(self.node, None)
        await groups.start(None)
        self.addAsyncCleanup(groups.stop, None)
        set_current_chat_session_id("a")

    async def call(self, tool_name, **arguments):
        return await self.node.call_tool("call_toolset_tool", {
            "toolset": "recording", "tool_name": tool_name, "arguments": arguments})

    async def start(self, **kwargs):
        start = await self.call("StartRecording", source="window", hwnd=32, **kwargs)
        self.assertEqual(start.structured_content["status"], "recording")
        self.assertGreaterEqual(start.structured_content["frames"], 1)
        return start.structured_content["recording_id"]

    async def test_live_frame_stop_and_export(self):
        key = await self.start(fps=25)
        job = self.recorder.lookup(key)
        live = await self.call("GetFrames", recording_id=key)
        self.assertEqual(live.content[1].mimeType, "image/jpeg")
        tick = time.perf_counter_ns()
        self.source.color = "red"
        await asyncio.sleep(.25)
        status = await self.call("StopRecording", recording_id=key)
        self.assertEqual(status.structured_content["status"], "stopped")
        self.assertTrue(self.source.closed.is_set())
        data = json.loads(job.timeline.read_text())
        self.assertEqual(len(data["frames"]), len(job.stamps))
        index = select_frame(job, start_ns=tick)
        self.assertGreater(index, 0)
        self.assertLess(job.stamps[index-1].start_ns, tick)
        self.assertGreaterEqual(job.stamps[index].start_ns, tick)
        result = await self.call("GetFrames", recording_id=key, start_ns=tick, count=2)
        self.assertEqual(len(result.content), 3)
        clip = (await self.call("ExportClip", recording_id=key, start_ns=tick,
                                end_frame=index+2)).structured_content
        self.assertEqual(clip["frames"], 2)
        self.assertEqual(read_jpeg(Path(clip["path"]), 0), read_jpeg(job.path, index))
        self.assertNotEqual(read_jpeg(job.path, index), read_jpeg(job.path, 0))
        self.assertTrue(job.path.exists())
        self.assertEqual((await self.recorder.stop(key))["status"], "stopped")
        for args in ({"start_ns": 10**18}, {"start_frame": 0, "start_ns": tick},
                     {"start_frame": index, "end_frame": index}):
            with self.assertRaises(ToolError):
                await self.call("ExportClip", recording_id=key, **args)

    async def test_interrupted_export_never_publishes_partial_files(self):
        key = await self.start()
        await self.recorder.stop(key)
        files = set(self.root.iterdir())
        with patch("extensions.recording.service.write_timeline", side_effect=OSError("disk full")):
            with self.assertRaises(ToolError):
                await self.call("ExportClip", recording_id=key)
        self.assertEqual(files, set(self.root.iterdir()))

    async def test_expiry_and_single_recording(self):
        key = await self.start()
        self.assertEqual((await self.call("GetRecordingStatus")).structured_content["recording_id"], key)
        with self.assertRaises(ToolError):
            await self.start()
        set_current_chat_session_id("b")
        for name in ("StopRecording", "GetRecordingStatus", "GetFrames"):
            with self.assertRaises(ToolError):
                await self.call(name, recording_id=key)
        set_current_chat_session_id("a")
        job = self.recorder.lookup(key)
        await self.recorder.stop(key)
        job.ended_at -= 3610
        with self.assertRaises(ToolError):
            self.recorder.lookup(key)
        self.assertTrue(job.path.exists())

    async def test_invalid_source_never_opens_recorder(self):
        for args in ({"source": "window"}, {"source": "region"},
                     {"source": "region", "region": [0, 0, 4, 4], "hwnd": 34},
                     {"source": "desktop", "hwnd": 24}, {"source": "desktop", "fps": 0},
                     {"source": "desktop", "max_seconds": 0}):
            with self.assertRaises(Exception):
                await self.call("StartRecording", **args)
        self.assertFalse(self.recorder.jobs)

    async def test_slow_capture_and_duration(self):
        self.source.delay = .078
        job = self.recorder.lookup(await self.start(max_seconds=1, fps=30))
        self.assertTrue(await asyncio.to_thread(job.finished.wait, 3))
        report = job.status()
        self.assertEqual(report["reason"], "duration_limit")
        self.assertGreater(report["repeated_frames"], 0)
        self.assertEqual(report["frames"], 30)
        for i, stamp in enumerate(job.stamps):
            self.assertLessEqual(stamp.source_frame, i)
            self.assertEqual(stamp, job.stamps[stamp.source_frame])

    async def test_cancel_while_arming_stops_worker(self):
        self.source.delay = .2
        task = asyncio.create_task(self.recorder.start(10, 60, {}))
        while not self.recorder.jobs:
            await asyncio.sleep(.001)
        job = self.recorder.lookup(None)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(await asyncio.to_thread(job.finished.wait, 2))
        self.assertTrue(self.source.closed.is_set())
        self.assertFalse(job.path.exists())

    async def test_error_after_start_preserves_last_complete_frame(self):
        job = self.recorder.lookup(await self.start())
        self.source.fail = True
        self.assertTrue(await asyncio.to_thread(job.finished.wait, 2))
        self.assertEqual(job.status()["status"], "failed")
        self.assertEqual(job.status()["reason"], "capture_error")
        self.assertEqual(job.peek()[1], read_jpeg(job.path, len(job.stamps)-1))

    async def test_expired_first_frame_never_reports_ready(self):
        self.source.delay = 1.03
        with self.assertRaisesRegex(ToolError, "expired"):
            await self.start(max_seconds=1)
        job = self.recorder.lookup(None)
        self.assertTrue(job.finished.is_set())
        self.assertFalse(job.stamps)
        self.assertEqual(list(self.root.iterdir()), [])

    async def test_first_frame_write_failure_leaves_no_broken_avi(self):
        with patch("extensions.recording.session.AviWriter.write", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(ToolError, "disk full"):
                await self.start()
        self.assertEqual(list(self.root.iterdir()), [])

    async def test_metadata_failure_never_publishes_damaged_json(self):
        key = await self.start()
        job = self.recorder.lookup(key)

        def truncated(path, *args):
            path.write_text("{")
            raise OSError("metadata error")

        with patch("extensions.recording.session.write_timeline", side_effect=truncated):
            result = await self.recorder.stop(key)
        self.assertEqual(result["status"], "failed")
        self.assertIsNone(result["timeline"])
        self.assertEqual(list(self.root.iterdir()), [job.path])
        self.assertTrue(read_jpeg(job.path, 0))

    async def test_reserve_checked_for_short_export_at_nonzero_offset(self):
        key = await self.start()
        job = self.recorder.lookup(key)
        async with asyncio.timeout(2):
            while len(job.stamps) < 2:
                await asyncio.sleep(.01)
        await self.recorder.stop(key)
        before = set(self.root.iterdir())
        with patch("extensions.recording.session.shutil.disk_usage") as usage:
            usage.return_value.free = RESERVE_BYTES + 1
            with self.assertRaisesRegex(ToolError, "free space"):
                await self.call("ExportClip", recording_id=key, start_frame=1, end_frame=2)
        self.assertEqual(before, set(self.root.iterdir()))

    async def test_abandoned_plan_stops_its_own_background_work(self):
        waiting = asyncio.Event()

        @self.node.tool()
        async def hold():
            waiting.set()
            await asyncio.sleep(15)

        async def start_plan(actions):
            waiting.clear()
            task = asyncio.create_task(self.node.call_tool("call_toolset_tool", {
                "toolset": "sync", "tool_name": "RunSynchronized",
                "arguments": {"lead_ms": 0, "actions": actions}}))
            await asyncio.wait_for(waiting.wait(), 3)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        await start_plan([
            {"toolset": "recording", "tool_name": "StartRecording",
             "arguments": {"source": "window", "hwnd": 55}},
            {"tool_name": "hold", "after": [0]}])
        job = self.recorder.lookup(None)
        self.assertTrue(await asyncio.to_thread(job.finished.wait, 2))
        self.assertEqual(job.reason, "stop_requested")
        other = self.recorder.lookup(await self.start())
        await start_plan([{"tool_name": "hold"}])
        self.assertTrue(other.is_active())

    async def test_ended_resource_blocks_delayed_dispatch(self):
        invoked = []

        @self.node.tool()
        async def marker():
            invoked.append("called")

        @self.node.tool()
        async def stop_job():
            await self.recorder.stop(self.recorder.lookup(None).id)

        actions = [
            {"toolset": "recording", "tool_name": "StartRecording",
             "arguments": {"source": "window", "hwnd": 55}},
            {"tool_name": "stop_job", "after": [0]},
            {"tool_name": "marker", "after": [0, 1]}]
        response = await self.node.call_tool("call_toolset_tool", {
            "toolset": "sync", "tool_name": "RunSynchronized",
            "arguments": {"lead_ms": 0, "actions": actions}})
        last = response.structured_content["actions"][-1]
        self.assertEqual(last["status"], "skipped")
        self.assertEqual(last["reason"], "resource_no_longer_ready")
        self.assertFalse(invoked)

    async def test_shutdown_rejects_concurrent_starts(self):
        await self.start()
        await self.recorder.shutdown()
        with self.assertRaisesRegex(ToolError, "shutting down"):
            await self.start()

    async def test_sync_only_triggers_after_first_capture(self):
        @self.node.tool()
        async def trigger() -> dict:
            return {"ready": bool(self.recorder.lookup(None).stamps)}

        args = {"actions": [
            {"toolset": "recording", "tool_name": "StartRecording",
             "arguments": {"source": "window", "hwnd": 55}},
            {"tool_name": "trigger", "after": [0]}]}
        async def execute():
            response = await self.node.call_tool("call_toolset_tool", {
                "toolset": "sync", "tool_name": "RunSynchronized", "arguments": args})
            return response.structured_content["actions"]
        self.source.fail = True
        a, b = await execute()
        self.assertEqual((a["status"], b["status"]), ("error", "skipped"))
        self.source.fail = False
        a, b = await execute()
        self.assertTrue(b["result"]["ready"])
        self.assertLessEqual(a["result"]["last_end_ns"], b["dispatch_ns"])
        await self.recorder.shutdown()
        self.assertTrue(self.source.closed.is_set())
