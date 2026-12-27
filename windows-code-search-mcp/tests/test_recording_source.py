"""ScreenSource tests use mocks, never the user's desktop."""
from contextlib import nullcontext
import unittest
from unittest.mock import Mock, patch

import bootstrap  # noqa: F401
from PIL import Image

from extensions.recording import source


class ScreenSourceTests(unittest.TestCase):
    def setUp(self):
        self.native = self.enterContext(patch.object(source, "native"))
        self.native.physical_pixels.side_effect = nullcontext
        self.native.geometry.return_value = (-400, -100, 800, 600)
        self.reader = Mock(return_value=Image.new("RGB", (800, 600), "green"))
        self.desktop = self.enterContext(patch.object(
            source, "_desktop_reader", side_effect=lambda _: nullcontext(self.reader)
        ))
        self.gui = self.enterContext(patch.object(source, "win32gui"))
        self.gui.IsWindow.return_value = self.gui.IsWindowVisible.return_value = True
        self.gui.IsIconic.return_value = False
        self.gui.GetAncestor.return_value = 99
        self.gui.GetClassName.return_value = "RecorderTest"
        self.gui.GetClientRect.return_value = (0, 0, 200, 100)
        self.enterContext(patch.object(source, "_is_hung", return_value=False))
        self.thread_pid = self.enterContext(patch.object(
            source.win32process, "GetWindowThreadProcessId", return_value=(100, 200)
        ))
        self.process = self.enterContext(patch.object(source.psutil, "Process"))
        self.process.return_value.create_time.return_value = 42
        self.window = self.enterContext(patch.object(
            source.ImageGrab, "grab", return_value=Image.new("RGB", (200, 100), "blue")
        ))

    def test_desktop_resolution_and_lifecycle(self):
        src = source.ScreenSource(max_width=200, max_height=180)
        with self.assertRaisesRegex(RuntimeError, "closed"):
            src.grab()
        with src:
            frame = src.grab()
            self.assertEqual((frame.size, frame.mode), ((200, 150), "RGB"))
            with self.assertRaisesRegex(RuntimeError, "already open"):
                src.__enter__()
        self.desktop.assert_called_once_with((-400, -100, 800, 600))
        self.window.assert_not_called()
        with self.assertRaisesRegex(RuntimeError, "closed"):
            src.grab()

    def test_negative_region_copies_only_requested_pixels(self):
        self.reader.return_value = Image.new("RGB", (160, 90), "blue")
        with source.ScreenSource(region=(-230, -90, 160, 90)) as src:
            self.assertEqual(src.grab().size, (160, 90))
        self.desktop.assert_called_once_with((-230, -90, 160, 90))
        self.window.assert_not_called()

    def test_reject_invalid_target(self):
        invalid = [
            {"hwnd": False}, {"hwnd": 0}, {"hwnd": -5}, {"hwnd": 2**32 + 200},
            {"hwnd": 7, "region": (0, 0, 100, 100)}, {"region": (0, 1, 2)},
            {"region": (False, 0, 1, 1)}, {"region": (0, 0, 8000, 9000)},
            {"region": (0, 0, 100, 0)}, {"region": (0, 0, 401, 100)},
            {"region": (-401, 0, 1, 1)}, {"max_height": 0},
        ]
        for kwargs in invalid:
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                with source.ScreenSource(**kwargs):
                    self.fail("Invalid source opened")
        self.desktop.assert_not_called()
        self.window.assert_not_called()

    def test_locked_at_open_or_during_frame(self):
        self.native.require_input.side_effect = RuntimeError("locked")
        with self.assertRaisesRegex(RuntimeError, "locked"), source.ScreenSource():
            self.fail("Locked desktop opened")
        self.desktop.assert_not_called()
        self.native.require_input.side_effect = [None, None, RuntimeError("locked")]
        with source.ScreenSource() as src, self.assertRaisesRegex(RuntimeError, "locked"):
            src.grab()
        self.reader.assert_called_once()

    def test_display_geometry_change_stops_before_read(self):
        with source.ScreenSource() as src:
            self.native.geometry.return_value = (0, 0, 800, 600)
            with self.assertRaisesRegex(RuntimeError, "changed"):
                src.grab()
        self.reader.assert_not_called()

    def test_window_reader_never_falls_back_to_desktop(self):
        with source.ScreenSource(hwnd=99) as src:
            frame = src.grab()
            self.assertEqual(frame.size, (200, 100))
            self.window.assert_called_once_with(window=99)
            self.window.return_value = Image.new("RGB", (200, 100), "black")
            with self.assertRaisesRegex(RuntimeError, "black"):
                src.grab()
            self.window.side_effect = OSError("unsupported")
            with self.assertRaisesRegex(OSError, "unsupported"):
                src.grab()
        self.desktop.assert_not_called()

    def test_minimized_host_stops_child_capture(self):
        self.gui.GetAncestor.return_value = 100
        with source.ScreenSource(hwnd=99) as src:
            self.gui.IsIconic.side_effect = lambda hwnd: hwnd == 100
            with self.assertRaisesRegex(RuntimeError, "minimized"):
                src.grab()
        self.window.assert_not_called()
        self.desktop.assert_not_called()

    def test_child_reparenting_stops_capture(self):
        root, parent = 100, 101
        self.gui.GetAncestor.side_effect = (
            lambda hwnd, kind: root if kind == source.win32con.GA_ROOT else parent
        )
        with source.ScreenSource(hwnd=99) as src:
            root = 200
            with self.assertRaisesRegex(RuntimeError, "changed"):
                src.grab()
            root, parent = 100, 102
            with self.assertRaisesRegex(RuntimeError, "changed"):
                src.grab()
        self.window.assert_not_called()
        self.desktop.assert_not_called()

    def test_minimized_closed_hidden_and_replaced_windows(self):
        with source.ScreenSource(hwnd=99) as src:
            for attr, value in (("IsWindow", False), ("IsWindowVisible", False),
                                ("IsIconic", True), ("GetClientRect", (0, 0, 210, 100))):
                with self.subTest(attr=attr), patch.object(self.gui, attr, return_value=value):
                    with self.assertRaises(RuntimeError):
                        src.grab()
            self.process.return_value.create_time.return_value = 43
            with self.assertRaisesRegex(RuntimeError, "changed"):
                src.grab()
        self.window.assert_not_called()
        self.desktop.assert_not_called()

    def test_scaled_client_pixels_are_stable_across_recording(self):
        self.gui.GetClientRect.return_value = (0, 0, 300, 150)
        with source.ScreenSource(hwnd=99) as src:
            self.assertEqual(src.grab().size, (200, 100))
            self.window.return_value = Image.new("RGB", (250, 125), "red")
            with self.assertRaisesRegex(RuntimeError, "changed"):
                src.grab()

    def test_changed_window_during_read_discards_frame(self):
        with source.ScreenSource(hwnd=99) as src:
            self.thread_pid.side_effect = [(100, 200), (101, 201)]
            with self.assertRaisesRegex(RuntimeError, "changed"):
                src.grab()
        self.window.assert_called_once_with(window=99)
        self.desktop.assert_not_called()


class GdiTests(unittest.TestCase):
    def test_release_handles_after_creation_failure(self):
        with patch.object(source, "_get_dc", return_value=1), \
             patch.object(source, "_new_dc", return_value=2), \
             patch.object(source, "_dib", return_value=None), \
             patch.object(source, "_release_dc") as release, \
             patch.object(source, "_delete_dc") as close:
            with self.assertRaisesRegex(RuntimeError, "CreateDIBSection"):
                with source._desktop_reader((0, 0, 128, 128)):
                    self.fail("Invalid DIB opened")
            close.assert_called_once_with(2)
            release.assert_called_once_with(None, 1)
