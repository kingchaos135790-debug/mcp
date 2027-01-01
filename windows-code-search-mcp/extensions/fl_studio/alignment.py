"""Check clip boundaries and publish verified, non-overwriting Playlist moves."""

import os
from struct import pack
from tempfile import NamedTemporaryFile

from .locking import current_dispatch
from .media.files import local_path
from .playlist import MAX_TICK, Playlist


def conflicts(song, clip, start, end):
    for other in song.clips.values():
        if other == clip or other.start_tick >= end or other.end_tick <= start:
            continue
        if other.track == clip.track:
            yield {"issue": "track_overlap", "clip_id": other.clip_id}
        elif (other.kind, other.source_id) == (clip.kind, clip.source_id):
            yield {"issue": "duplicate_layer", "clip_id": other.clip_id}


def validate(song, clip, marker, expected_tick, previous_clip_id, next_clip_id,
             grid_ticks, require_first_note, silent_track):
    if marker is not None:
        matches = [m["tick"] for m in song.markers if m["name"] == marker]
        if len(matches) != 1 or expected_tick is not None:
            raise ValueError("Specify one unique marker or expected_tick")
        expected_tick = matches[0]
    if expected_tick is not None and not 0 <= expected_tick <= MAX_TICK:
        raise ValueError("Invalid expected_tick")
    if silent_track is not None and (not 1 <= silent_track <= 500 or expected_tick is None):
        raise ValueError("silent_track needs a valid track and a marker or expected_tick")
    if clip.clip_id in (previous_clip_id, next_clip_id):
        raise ValueError("A clip cannot be its own neighbor")
    start, end = clip.start_tick, clip.end_tick
    detail = song.describe(clip)
    issues = list(conflicts(song, clip, start, end))
    if expected_tick is not None and start != expected_tick:
        issues.append(dict(issue="start_offset", delta_ticks=start - expected_tick))
    if grid_ticks is not None:
        if grid_ticks <= 0:
            raise ValueError("grid_ticks must be positive")
        for edge, tick in (("start", start), ("end", end)):
            if tick % grid_ticks:
                issues.append(dict(issue="off_grid", edge=edge, remainder_ticks=tick % grid_ticks))
    if require_first_note and detail["first_note_tick"] != start:
        issues.append(dict(issue="missing_note_at_start", first_note_tick=detail["first_note_tick"]))
    for side, neighbor in (("previous", previous_clip_id), ("next", next_clip_id)):
        if neighbor is not None:
            other = song.get(neighbor)
            delta = start - other.end_tick if side == "previous" else other.start_tick - end
            if delta:
                issues.append(dict(issue="gap" if delta > 0 else "overlap", side=side,
                                   clip_id=neighbor, delta_ticks=delta))
    if silent_track is not None:
        if expected_tick >= end:
            raise ValueError("Empty silent_track interval")
        for other in song.clips.values():
            if other.track == silent_track and other.start_tick < end and other.end_tick > expected_tick:
                issues.append(dict(issue="unexpected_layer", clip_id=other.clip_id, track=silent_track))
    return dict(**song.metadata(), clip=detail, expected_tick=expected_tick, aligned=not issues,
                issue_count=len(issues), issues=issues[:50])


def move(song, clip, output_path, target_tick, expected_start_tick, expected_sha256):
    if song.sha != expected_sha256 or expected_start_tick != clip.start_tick:
        raise ValueError("Stale project or clip position. Read the saved Playlist again.")
    output = local_path(output_path)
    if output.parent != song.path.parent or output.suffix.lower() != ".flp":
        raise ValueError("Choose a new sibling .flp file")
    if output.exists():
        raise FileExistsError(str(output))
    end = target_tick + clip.end_tick - clip.start_tick
    if target_tick < 0 or target_tick == clip.start_tick or end > MAX_TICK:
        raise ValueError("Invalid or unchanged target_tick")
    conflict = next(conflicts(song, clip, target_tick, end), None)
    if conflict:
        raise ValueError(f"Destination conflict: {conflict}")
    records = [c.raw for c in song.clips.values()]
    if records != sorted(records, key=_start):
        raise ValueError("Unsupported unsorted Playlist")
    records[records.index(clip.raw)] = pack("<I", target_tick) + clip.raw[4:]
    block = b"".join(sorted(records, key=_start))
    pos = song.offset
    edited = song.data[:pos] + block + song.data[pos + len(block):]
    # Publish only after reading the staged FLP back. link() fails if another
    # caller has taken the output name, even after the existence check above.
    staged = NamedTemporaryFile(dir=output.parent, suffix=".flp", delete=False)
    temp = output.parent / staged.name
    try:
        with staged:
            staged.write(edited)
        result = Playlist(temp, song.arrangement)
        moved = result.get(clip.clip_id)
        if (result.data != edited or moved.start_tick != target_tick or moved.end_tick != end
                or moved.raw[4:] != clip.raw[4:] or len(result.clips) != len(song.clips)):
            raise ValueError("Playlist move failed verification")
        dispatch = current_dispatch.get()
        if dispatch and dispatch.cancelled.is_set():
            raise RuntimeError("Playlist edit cancelled")
        with song.path.open("rb") as source:
            if source.read(len(song.data) + 1) != song.data:
                raise ValueError("Source changed during edit")
        os.link(temp, output)
    finally:
        temp.unlink(missing_ok=True)
    result.path = output
    return dict(**result.metadata(), previous_start_tick=clip.start_tick, clip=result.describe(moved))


def _start(record):
    return int.from_bytes(record[:4], "little")
