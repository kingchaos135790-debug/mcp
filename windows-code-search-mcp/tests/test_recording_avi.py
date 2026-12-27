"""Round-trip and corruption checks for the recorder's single-stream AVI."""

from io import BytesIO
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

import bootstrap  # noqa: F401
from extensions.recording.avi import AviWriter, read_jpeg


def jpeg(color, size=(80, 48)):
    data = BytesIO()
    Image.new("RGB", size, color).save(data, "JPEG")
    return data.getvalue()


class AviTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "record.avi"

    def test_stream_headers_index_padding_and_seeking(self):
        red = jpeg("red")
        # A one-byte JPEG comment flips parity without changing image content.
        frames = [red, red[:2] + b"\xff\xfe\x00\x03!" + red[2:], jpeg("blue")]
        with AviWriter(self.path, 80, 48, 60) as writer:
            for frame in frames:
                writer.write(frame)
        data = self.path.read_bytes()
        self.assertEqual(writer.count, 3)
        self.assertEqual(writer.size, len(data))
        self.assertEqual(struct.unpack_from("<4sI4s", data), (b"RIFF", len(data) - 8, b"AVI "))
        main = struct.unpack_from("<14I", data, data.index(b"avih") + 8)
        self.assertEqual(main[0], 16667)
        self.assertEqual((main[4], main[6], main[8], main[9]), (3, 1, 80, 48))
        stream = data.index(b"strh") + 8
        self.assertEqual(data[stream:stream + 8], b"vidsMJPG")
        self.assertEqual(struct.unpack_from("<4I", data, stream + 20), (1, 60, 0, 3))
        movi = data.index(b"movi")
        idx = movi + struct.unpack_from("<I", data, movi - 4)[0]
        self.assertEqual(data[idx:idx + 8], b"idx1" + struct.pack("<I", 48))
        pos = movi + 4
        for i, frame in enumerate(frames):
            self.assertEqual(
                struct.unpack_from("<4sIII", data, idx + 8 + 16 * i),
                (b"00dc", 16, pos - movi, len(frame)),
            )
            self.assertEqual(struct.unpack_from("<4sI", data, pos), (b"00dc", len(frame)))
            pos += 8 + len(frame)
            if pos % 2:
                self.assertEqual(data[pos], 0)
                pos += 1
        self.assertEqual(pos, idx)
        for i in (2, 0, 1):
            frame = read_jpeg(self.path, i)
            self.assertEqual(frame, frames[i])
            with Image.open(BytesIO(frame)) as image:
                image.load()
                self.assertEqual(image.size, (80, 48))
                self.assertGreater(image.getpixel((10, 10))[2 if i == 2 else 0], 240)

    def test_close_after_error_and_exclusive_output(self):
        frame = jpeg("red")
        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            with AviWriter(self.path, 80, 48, 30) as writer:
                writer.write(frame)
                raise RuntimeError("interrupted")
        writer.close()
        with self.assertRaises(ValueError):
            writer.write(frame)
        with self.assertRaises(FileExistsError):
            AviWriter(self.path, 80, 48, 30)
        self.assertEqual(read_jpeg(self.path, 0), frame)

    def test_invalid_format_and_frame_bounds(self):
        for args in [(0, 48, 10), (80, -1, 10), (80, 48, True), (80, 48, 0), (8000, 8000, 1)]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                AviWriter(self.path, *args)
        self.assertFalse(self.path.exists())
        with AviWriter(self.path, 80, 48, 24) as writer:
            for frame in (b"bad", jpeg("red")[:-1], jpeg("blue", (48, 80))):
                with self.assertRaises(ValueError):
                    writer.write(frame)
            self.assertEqual(writer.count, 0)
        with self.assertRaises(IndexError):
            read_jpeg(self.path, 0)

    def test_reserves_index_space_at_limit(self):
        frame = jpeg("red")
        with AviWriter(self.path, 80, 48, 24) as writer:
            writer.write(frame)
            second_end = writer.size + 8 + len(frame) + (len(frame) & 1)
            with patch("extensions.recording.avi.MAX_BYTES", second_end + 8 + 32 - 1):
                with self.assertRaises(OverflowError):
                    writer.write(frame)
            self.assertEqual(writer.count, 1)
        self.assertEqual(read_jpeg(self.path, 0), frame)

    def test_reject_frame_without_scan_or_scan_payload(self):
        frame = jpeg("red")
        sos = frame.index(b"\xff\xda")
        payload = sos + 2 + struct.unpack_from(">H", frame, sos + 2)[0]
        with AviWriter(self.path, 80, 48, 30) as writer:
            for cut in (sos, payload):
                with self.assertRaises(ValueError):
                    writer.write(frame[:cut] + b"\xff\xd9")
            writer.write(frame)
        self.assertEqual(read_jpeg(self.path, 0), frame)

    def test_reject_index_pointing_to_another_valid_chunk(self):
        with AviWriter(self.path, 80, 48, 30) as writer:
            for color in ("red", "blue", "green", "white", "black"):
                writer.write(jpeg(color))
        good = self.path.read_bytes()
        index = good.rindex(b"idx1") + 8
        for target, wrong in ((0, 1), (2, 1), (4, 3)):
            data = bytearray(good)
            dst, src = index + target * 16, index + wrong * 16
            data[dst:dst+16] = data[src:src+16]
            self.path.write_bytes(data)
            with self.assertRaises(ValueError):
                read_jpeg(self.path, target)

    def test_corrupt_offsets_lengths_and_truncation(self):
        with AviWriter(self.path, 80, 48, 24) as writer:
            writer.write(jpeg("red"))
        for number in (-1, 1, True, 0.5):
            with self.assertRaises(IndexError):
                read_jpeg(self.path, number)
        good = self.path.read_bytes()
        movi = good.index(b"movi")
        for damaged in (good[:-1], good[:100], good[:-8] + b"\xff" * 8,
                        good[:-4] + b"\xff" * 4, good[:movi + 4] + b"FAIL" + good[movi + 8:]):
            self.path.write_bytes(damaged)
            with self.assertRaises(ValueError):
                read_jpeg(self.path, 0)
