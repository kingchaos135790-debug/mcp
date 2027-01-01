"""Small synthetic saved projects for offline alignment and write safety tests."""

from pathlib import Path
from struct import pack
import tempfile
import unittest
from unittest.mock import patch

from extensions.fl_studio.alignment import move
from extensions.fl_studio.playlist import Playlist
from extensions.fl_studio.tools.playlist import register_playlist_tools


def event(key, raw):
    header = bytes([key])
    if key >= 192:
        size = len(raw)
        while size >= 128:
            header += bytes([128 | (size & 127)])
            size >>= 7
        header += bytes([size])
    return header + raw


def label(key, name):
    return event(key, (name + "\0").encode("utf-16-le"))


def row(cid, start, track=1, source=1):
    return pack("<IHHIH10xIII52x", start, 20480, 20480 + source, 96, 500 - track, 0, 96, cid)


def project(block, extra=b""):
    data = (event(199, b"26.2.3.5893\0") + b"\xac\x01\x01\x00\xc0\x03abc"
            + event(65, pack("<H", 1)) + label(193, "Keys")
            + event(224, pack("<I20x", 1))
            + event(99, b"\0\0") + label(241, "Main") + event(233, block)
            + event(148, pack("<I", 96)) + label(205, "B") + extra)
    return pack("<4sIHHH4sI", b"FLhd", 6, 0, 1, 96, b"FLdt", len(data)) + data


class Offline:
    def tool(self, *, live):
        assert not live

        def register(fn):
            setattr(self, fn.__name__, fn)
            return fn
        return register


class PlaylistTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "in.flp"
        self.output = self.path.with_name("out.flp")
        self.block = row(1, 0) + row(2, 96) + row(3, 192)
        self.path.write_bytes(project(self.block))
        self.song = Playlist(self.path)
        self.tools = Offline()
        register_playlist_tools(self.tools)

    def check(self, cid=2, **kwargs):
        return self.tools.fl_validate_alignment(str(self.path), cid, **kwargs)

    def test_paging_and_boundaries(self):
        page = self.tools.fl_get_playlist_clips(str(self.path), query="kEY", limit=1)
        self.assertEqual((page["total"], page["next_offset"]), (3, 1))
        self.assertTrue(self.check(marker="B", previous_clip_id=1, next_clip_id=3, grid_ticks=48)["aligned"])
        self.assertEqual(self.check(expected_tick=0)["issues"][0]["delta_ticks"], 96)
        self.assertEqual(self.check(require_first_note=True)["issues"][0]["first_note_tick"], 97)
        self.assertEqual(self.check(next_clip_id=1)["issues"][0]["issue"], "overlap")
        with self.assertRaises(ValueError):
            self.check(marker="Missing")
        with self.assertRaises(ValueError):
            self.check(grid_ticks=0)

    def test_arrangement_and_duplicate_marker(self):
        extra = (event(148, pack("<I", 192)) + label(205, "B")
                 + event(99, pack("<H", 1)) + event(233, row(2, 350)))
        self.path.write_bytes(project(self.block, extra))
        with self.assertRaises(ValueError):
            self.check(marker="B")
        self.assertEqual(self.check(arrangement=1)["clip"]["start_tick"], 350)
        self.assertEqual(Playlist(self.path, 1).markers, [])

    def test_duplicates_and_overlaps(self):
        self.path.write_bytes(project(self.block + row(4, 192, 2) + row(5, 193, 1, 2)))
        issues = self.check(3)["issues"]
        self.assertEqual({i["issue"] for i in issues}, {"duplicate_layer", "track_overlap"})

    def test_reject_corrupt_and_unsupported(self):
        for data in [project(self.block)[:-1], project(self.block, b"\xe9\x80"),
                     project(row(1, 0) * 2), project(bytes(80)), project(bytes(88)),
                     project(self.block).replace(b"26.2.", b"26.3.")]:
            with self.subTest(size=len(data)), self.assertRaises(ValueError):
                self.path.write_bytes(data)
                Playlist(self.path)

    def edit(self, tick=384, start=96, sha=None):
        return move(self.song, self.song.get(2), str(self.output), tick, start, sha or self.song.sha)

    def test_only_position_and_order_change(self):
        self.edit()
        self.assertEqual(self.output.read_bytes(), project(row(1, 0) + row(3, 192) + row(2, 384)))
        self.assertEqual(self.path.read_bytes(), project(self.block))
        with self.assertRaises(FileExistsError):
            self.edit(500)

    def test_fail_closed(self):
        for args in [dict(tick=-1), dict(tick=48), dict(tick=96), dict(tick=2**32),
                     dict(start=0), dict(sha="wrong")]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.edit(**args)
        with patch("extensions.fl_studio.alignment.os.link", side_effect=FileExistsError):
            with self.assertRaises(FileExistsError):
                self.edit()
        self.path.write_bytes(project(row(2, 192)))
        with self.assertRaisesRegex(ValueError, "Source changed"):
            self.edit()
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
