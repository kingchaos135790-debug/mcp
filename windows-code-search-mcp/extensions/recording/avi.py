"""Small single-stream MJPEG AVI 1.0 container. Each JPEG is a key frame."""

from __future__ import annotations

from pathlib import Path
from struct import Struct, pack, unpack_from

# Stay within signed 32-bit seek offsets for older Windows readers.
MAX_BYTES = 2**31 - 1
MAX_JPEG = 64 * 1024 * 1024
MAX_FRAMES = 1_000_000
_INDEX = Struct("<4sIII")
_CHUNK = Struct("<4sI")
_HAS_INDEX = _KEYFRAME = 0x10


def _check_format(width: int, height: int, fps: int) -> None:
    if not all(type(n) is int for n in (width, height, fps)):
        raise ValueError("AVI dimensions and frame rate must be integers")
    if not (1 <= width <= 32767 and 1 <= height <= 32767 and width * height <= 32_000_000):
        raise ValueError("Unsupported AVI dimensions")
    if not 1 <= fps <= 240:
        raise ValueError("Invalid AVI frame rate")


def _check_jpeg(jpeg: bytes, width: int, height: int) -> None:
    """Check the encoder's JPEG framing and size without decoding the pixels."""
    if not isinstance(jpeg, bytes) or len(jpeg) > MAX_JPEG:
        raise ValueError("Expected JPEG bytes within the frame limit")
    if not jpeg.startswith(b"\xff\xd8") or not jpeg.endswith(b"\xff\xd9"):
        raise ValueError("Incomplete JPEG")
    pos = 2
    seen_frame = False
    while pos + 4 <= len(jpeg) and jpeg[pos] == 0xFF:
        marker = jpeg[pos + 1]
        length = unpack_from(">H", jpeg, pos + 2)[0]
        end = pos + 2 + length
        if length < 2 or end > len(jpeg) - 2:
            break
        if marker == 0xC0:
            if seen_frame or length < 11 or length != 8 + 3 * jpeg[pos + 9]:
                raise ValueError("Invalid baseline JPEG header")
            if unpack_from(">BHH", jpeg, pos + 4) != (8, height, width):
                raise ValueError("JPEG dimensions or depth mismatch")
            seen_frame = True
        elif marker == 0xDA:
            # A frame header alone is not a decodable image. Require a scan
            # header and at least one byte before the end-of-image marker.
            if not seen_frame or length < 8 or length != 6 + 2 * jpeg[pos + 4] or end >= len(jpeg) - 2:
                raise ValueError("Invalid JPEG scan")
            return
        pos = end
    raise ValueError("Expected a baseline JPEG frame")


def _chunk(tag: bytes, payload: bytes) -> bytes:
    return _CHUNK.pack(tag, len(payload)) + payload


def _header(width, height, fps, count, peak, movi_size, file_size):
    avih = pack(
        "<14I", round(1_000_000 / fps), min(0xFFFFFFFF, (peak + 9) * fps), 0,
        _HAS_INDEX, count, 0, 1, peak, width, height, 0, 0, 0, 0,
    )
    strh = pack(
        "<4s4sIHH8I4h", b"vids", b"MJPG", 0, 0, 0, 0, 1, fps, 0,
        count, peak, 0xFFFFFFFF, 0, 0, 0, width, height,
    )
    strf = pack(
        "<IiiHH4sIiiII", 40, width, height, 1, 24, b"MJPG",
        ((width * 3 + 3) & ~3) * height, 0, 0, 0, 0,
    )
    stream = _chunk(b"LIST", b"strl" + _chunk(b"strh", strh) + _chunk(b"strf", strf))
    hdrl = _chunk(b"LIST", b"hdrl" + _chunk(b"avih", avih) + stream)
    return (_CHUNK.pack(b"RIFF", file_size - 8) + b"AVI " + hdrl
            + _CHUNK.pack(b"LIST", movi_size) + b"movi")


_HEADER_SIZE = len(_header(1, 1, 1, 0, 0, 4, 8))
_MOVI = _HEADER_SIZE - 4  # idx1 offsets are relative to the movi FOURCC.


class AviWriter:
    """Create a new AVI. Close before reading or publishing the file."""

    def __init__(self, path: Path, width: int, height: int, fps: int):
        _check_format(width, height, fps)
        self._format = (width, height, fps)
        self._index = bytearray()
        self._peak = 0
        self.size = _HEADER_SIZE
        self._file = Path(path).open("xb")
        try:
            self._file.write(bytes(_HEADER_SIZE))
        except BaseException:
            self._file.close()
            raise

    @property
    def count(self) -> int:
        return len(self._index) // _INDEX.size

    def write(self, jpeg: bytes) -> None:
        if self._file.closed:
            raise ValueError("AVI already closed")
        _check_jpeg(jpeg, *self._format[:2])
        n = len(jpeg)
        end = self.size + _CHUNK.size + n + (n & 1)
        projected = end + _CHUNK.size + len(self._index) + _INDEX.size
        if projected > MAX_BYTES or self.count >= MAX_FRAMES:
            raise OverflowError("AVI 1.0 recording limit reached")
        entry = _INDEX.pack(b"00dc", _KEYFRAME, self.size - _MOVI, n)
        self._file.write(_CHUNK.pack(b"00dc", n))
        self._file.write(jpeg)
        if n & 1:
            self._file.write(b"\0")
        self._index.extend(entry)
        self._peak = max(self._peak, n)
        self.size = end

    def close(self) -> None:
        if self._file.closed:
            return
        with self._file as output:
            # Exclude any incomplete last write from the finalized movie.
            output.seek(self.size)
            movi_size = self.size - _MOVI
            output.write(_CHUNK.pack(b"idx1", len(self._index)))
            output.write(self._index)
            self.size = output.tell()
            output.truncate()
            output.seek(0)
            output.write(_header(*self._format, self.count, self._peak, movi_size, self.size))

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()


def read_jpeg(path: Path, index: int) -> bytes:
    """Read a zero-based frame from a finalized file written by AviWriter."""
    if type(index) is not int or index < 0:
        raise IndexError("Invalid AVI frame index")
    with Path(path).open("rb") as stream:
        size = stream.seek(0, 2)
        stream.seek(0)
        header = stream.read(_HEADER_SIZE)
        if len(header) != _HEADER_SIZE or not _HEADER_SIZE + _CHUNK.size <= size <= MAX_BYTES:
            raise ValueError("Incomplete or oversized AVI file")
        count, _, _, peak, width, height = unpack_from("<6I", header, 48)
        fps = unpack_from("<I", header, 132)[0]
        movi_size = unpack_from("<I", header, _MOVI - 4)[0]
        _check_format(width, height, fps)
        idx1 = _MOVI + movi_size
        index_size = count * _INDEX.size
        if (count > MAX_FRAMES or peak > MAX_JPEG or idx1 < _HEADER_SIZE
                or idx1 + _CHUNK.size + index_size != size
                or header != _header(width, height, fps, count, peak, movi_size, size)):
            raise ValueError("Invalid AVI header")
        if index >= count:
            raise IndexError("AVI frame index outside recording")
        stream.seek(idx1)
        if stream.read(_CHUNK.size) != _CHUNK.pack(b"idx1", index_size):
            raise ValueError("Missing AVI index")
        # Read adjacent entries together so even a valid chunk cannot be
        # silently returned for the wrong frame after an index was damaged.
        left, right = max(index - 1, 0), min(index + 2, count)
        stream.seek(left * _INDEX.size, 1)
        span = (right - left) * _INDEX.size
        entries = stream.read(span)
        if len(entries) != span:
            raise ValueError("Truncated AVI index")
        expected = 4 if left == 0 else None
        for tag, flag, offset, length in _INDEX.iter_unpack(entries):
            if (tag != b"00dc" or flag != _KEYFRAME or offset < 4 or offset & 1 or length > peak
                    or (expected is not None and offset != expected)):
                raise ValueError("Invalid AVI frame offset or length")
            expected = offset + _CHUNK.size + length + (length & 1)
        if expected > movi_size or (right == count and expected != movi_size):
            raise ValueError("Invalid AVI frame boundary")
        tag, _, offset, length = _INDEX.unpack_from(entries, (index - left) * _INDEX.size)
        start = _MOVI + offset
        stream.seek(start)
        if stream.read(_CHUNK.size) != _CHUNK.pack(tag, length):
            raise ValueError("Mismatched AVI chunk")
        jpeg = stream.read(length)
        if len(jpeg) != length:
            raise ValueError("Truncated AVI frame")
        _check_jpeg(jpeg, width, height)
        return jpeg
