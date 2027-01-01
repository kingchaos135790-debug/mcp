"""Saved FL Studio Playlist snapshots. Keep unknown event and clip bytes intact."""

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from struct import Struct, unpack_from

from .media.files import existing

HEADER = Struct("<4sIHHH4sI")
MAX_BYTES = 256 * 1024 * 1024
MAX_TICK = 0x7FFFFFFF
CLIP_SIZE = 88


def _events(data):
    pos = HEADER.size
    while pos < len(data):
        key = data[pos]
        pos += 1
        kind = key >> 6
        if key == 172:  # Extended event descriptor, type in the two high bits.
            if pos + 4 > len(data):
                raise ValueError("Truncated extended event")
            kind = data[pos + 3] >> 6
            pos += 4
        if kind == 3:
            size = 0
            for shift in range(0, 35, 7):
                if pos >= len(data):
                    raise ValueError("Truncated FLP event length")
                byte = data[pos]
                pos += 1
                size |= (byte & 127) << shift
                if byte < 128:
                    break
            else:
                raise ValueError("Invalid FLP event length")
        else:
            size = 1 << kind
        if pos + size > len(data):
            raise ValueError("Truncated FLP event")
        yield key, pos, data[pos:pos + size]
        pos += size


def _text(raw):
    return raw.decode("utf-16-le").rstrip("\0")


def _number(raw):
    return int.from_bytes(raw, "little")


@dataclass(frozen=True)
class Clip:
    raw: bytes
    clip_id: int
    track: int
    kind: str
    source_id: int
    start_tick: int
    end_tick: int

    @classmethod
    def parse(cls, raw):
        start, base, item, length, lane = unpack_from("<IHHIH", raw)
        if base != 20480 or lane >= 500 or not length or start + length > MAX_TICK:
            raise ValueError("Unsupported Playlist clip layout or duration")
        kind = "pattern" if item > base else "channel"
        source = item - base if item > base else item
        return cls(raw, _number(raw[32:36]), 500 - lane, kind, source, start, start + length)


class Playlist:
    def __init__(self, path: str | Path, arrangement: int = 0):
        self.path = existing(path, {".flp"})
        with self.path.open("rb") as stream:
            self.data = stream.read(MAX_BYTES + 1)
        if not HEADER.size <= len(self.data) <= MAX_BYTES:
            raise ValueError("Invalid FLP size (maximum 256 MiB)")
        magic, size, fmt, _, self.ppq, tag, length = HEADER.unpack_from(self.data)
        if (magic, size, fmt, tag, length) != (b"FLhd", 6, 0, b"FLdt", len(self.data) - HEADER.size) or not self.ppq:
            raise ValueError("Invalid or unsupported FLP header")
        self.sha = sha256(self.data).hexdigest()
        self.arrangement = arrangement
        self.title = ""
        self.names = {}
        self.tracks = {}
        self.types = {}
        self.notes = {}
        self.markers = []
        self.offset = None
        self.clips = {}
        self._parse()

    def _parse(self):
        current = channel = pattern = track = marker = None
        version = None
        for key, pos, raw in _events(self.data):
            if key == 199:
                version = raw.rstrip(b"\0").decode("ascii")
            elif key == 65:
                pattern = _number(raw)
            elif key == 193 and pattern is not None:
                self.names["pattern", pattern] = _text(raw)
            elif key == 224 and pattern is not None:
                if len(raw) % 24:
                    raise ValueError("Unsupported note record layout")
                self.notes[pattern] = raw
            elif key == 64:
                channel = _number(raw)
            elif key == 21 and channel is not None:
                self.types[channel] = {4: "audio", 5: "automation"}.get(raw[0], "channel")
            elif key == 203 and channel is not None:
                self.names["channel", channel] = _text(raw)
            elif key == 99:
                current = _number(raw)
                track = marker = None
            elif current == self.arrangement:
                if key == 241:
                    self.title = _text(raw)
                elif key == 233:
                    if self.offset is not None or len(raw) % CLIP_SIZE:
                        raise ValueError("Expected a single 88-byte-record Playlist")
                    self.offset = pos
                    for i in range(0, len(raw), CLIP_SIZE):
                        clip = Clip.parse(raw[i:i + CLIP_SIZE])
                        if clip.clip_id in self.clips:
                            raise ValueError("Ambiguous Playlist clip ID")
                        self.clips[clip.clip_id] = clip
                elif key == 148:
                    marker = {"tick": _number(raw) & 0x07FFFFFF, "name": ""}
                    self.markers.append(marker)
                elif key == 205 and marker is not None:
                    marker["name"] = _text(raw)
                    marker = None
                elif key == 238:
                    track = _number(raw[:4])
                elif key == 239 and track is not None:
                    self.tracks[track] = _text(raw)
        if not version or not version.startswith("26.2.") or self.offset is None:
            raise ValueError("Expected an FL 26.2 project with the requested saved arrangement")
        self.version = version

    def metadata(self):
        return dict(path=str(self.path), sha256=self.sha, ppq=self.ppq, version=self.version,
                    arrangement=self.arrangement, arrangement_name=self.title)

    def get(self, clip_id):
        if clip_id not in self.clips:
            raise ValueError(f"Unknown clip_id {clip_id} in this arrangement")
        return self.clips[clip_id]

    def describe(self, clip):
        kind = clip.kind
        first = None
        if kind == "pattern":
            # Only report note starts inside this slice, without inferring repeats.
            trim = _number(clip.raw[24:28])
            notes = self.notes.get(clip.source_id, b"")
            ticks = (clip.start_tick + unpack_from("<I", notes, i)[0] - trim
                     for i in range(0, len(notes), 24))
            first = min((t for t in ticks if clip.start_tick <= t < clip.end_tick), default=None)
        else:
            kind = self.types.get(clip.source_id, kind)
        return dict(clip_id=clip.clip_id, track=clip.track, track_name=self.tracks.get(clip.track, ""),
                    kind=kind, source_id=clip.source_id, name=self.names.get((clip.kind, clip.source_id), ""),
                    start_tick=clip.start_tick, end_tick=clip.end_tick,
                    length_ticks=clip.end_tick - clip.start_tick, first_note_tick=first)
