"""Media-path, MIDI and render-output regression tests."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import wave

import bootstrap  # noqa: F401
from extensions.fl_studio.media.files import list_assets, local_path
from extensions.fl_studio.media.midi_file import make_midi
from extensions.fl_studio.media.process import render_file, run_owned


def write_wav(path):
    with wave.open(str(path), "wb") as output:
        output.setparams((1, 2, 8000, 8, "NONE", "not compressed"))
        output.writeframes(bytes(16))


class MediaTests(unittest.TestCase):
    def test_catalog_pagination_and_midi_no_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.fxp").write_bytes(b"preset")
            (root / "b.fxp").write_bytes(b"preset")
            (root / "other.wav").write_bytes(b"audio")
            page = list_assets(root=root, kind="preset", limit=1)
            self.assertEqual(page["total"], 2)
            self.assertEqual(page["assets"][0]["name"], "a.fxp")
            self.assertEqual(page["next_offset"], 1)
            final = list_assets(root=root, kind="preset", offset=1, limit=1)
            self.assertEqual(final["assets"][0]["name"], "b.fxp")
            self.assertIsNone(final["next_offset"])
            path = root / "original.mid"
            tracks = [{"notes": [{"midi":60, "time":0, "duration":1}]}]
            self.assertEqual(make_midi(str(path), 120, tracks)["notes"], 1)
            before = path.read_bytes()
            self.assertEqual(before[:4], b"MThd")
            with self.assertRaises(FileExistsError):
                make_midi(str(path), 120, tracks)
            self.assertEqual(path.read_bytes(), before)
            with self.assertRaises(ValueError):
                local_path("relative.mid")

    def test_overlap_is_rejected_before_file_creation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"test.mid"
            tracks = [{"notes":[{"midi":60,"time":0,"duration":2},
                                {"midi":60,"time":1,"duration":1}]}]
            with self.assertRaisesRegex(ValueError, "Overlapping"):
                make_midi(str(path), 120, tracks)
            self.assertFalse(path.exists())

    def test_render_uses_private_staging_and_does_not_replace_racing_file(self):
        with tempfile.TemporaryDirectory() as tmp, patch("psutil.process_iter", return_value=[]), \
                patch("extensions.fl_studio.media.process.FL_EXE", Path(sys.executable)):
            project = Path(tmp)/"test.flp"
            project.touch()
            target = project.with_suffix(".wav")

            def render(args, timeout, cwd):
                destination = Path(next(arg[2:] for arg in args if isinstance(arg, str)
                                        and arg.startswith("/O")))
                self.assertNotEqual(destination, target.parent)
                write_wav(destination/target.name)
                target.write_bytes(b"existing file")

            with patch("extensions.fl_studio.media.process.run_owned", side_effect=render):
                with self.assertRaisesRegex(RuntimeError, "Inspect"):
                    render_file(project, 10)
            self.assertEqual(target.read_bytes(), b"existing file")

    def test_valid_render_is_published(self):
        with tempfile.TemporaryDirectory() as tmp, patch("psutil.process_iter", return_value=[]), \
                patch("extensions.fl_studio.media.process.FL_EXE", Path(sys.executable)):
            project = Path(tmp)/"test.flp"
            project.touch()
            target = project.with_suffix(".wav")

            def render(args, timeout, cwd):
                destination = Path(next(arg[2:] for arg in args if isinstance(arg, str)
                                        and arg.startswith("/O")))
                write_wav(destination/target.name)

            with patch("extensions.fl_studio.media.process.run_owned", side_effect=render):
                result = render_file(project, 10)
            self.assertEqual(result["path"], str(target))
            self.assertEqual(list(Path(tmp).glob(".mcp-render-*")), [])

    def test_oversized_worker_output_is_not_silently_truncated(self):
        with self.assertRaisesRegex(RuntimeError, "exceeded"):
            run_owned([sys.executable, "-c", "print('x'*1000001)"], 10)
