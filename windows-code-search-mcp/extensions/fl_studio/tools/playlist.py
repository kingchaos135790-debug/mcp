"""Offline Playlist tools for saved FL Studio projects."""

from ..alignment import move, validate
from ..playlist import Playlist


def register_playlist_tools(tools):
    @tools.tool(live=False)
    def fl_get_playlist_clips(path: str, arrangement: int = 0, track: int | None = None,
                              query: str = "", offset: int = 0, limit: int = 20) -> dict:
        """Read saved FL 26.2 clips in ticks. Arrangement is zero-based, track one-based.
        Filter by source or track name. End ticks are exclusive. IDs apply only to this SHA.
        first_note_tick covers MIDI starts in the stored slice, excluding inferred loops.
        """
        if offset < 0 or not 1 <= limit <= 50 or (track is not None and not 1 <= track <= 500):
            raise ValueError("Invalid track or pagination")
        song = Playlist(path, arrangement)
        matches = [c for c in song.clips.values()
                   if (track is None or c.track == track)
                   and (query.casefold() in song.names.get((c.kind, c.source_id), "").casefold()
                        or query.casefold() in song.tracks.get(c.track, "").casefold())]
        page = [song.describe(c) for c in matches[offset:offset + limit]]
        return dict(**song.metadata(), clips=page, total=len(matches),
                    next_offset=offset + limit if offset + limit < len(matches) else None)

    @tools.tool(live=False)
    def fl_get_time_markers(path: str, arrangement: int = 0, offset: int = 0, limit: int = 50) -> dict:
        """List section markers in ticks from a saved FL 26.2 arrangement (zero-based)."""
        if offset < 0 or not 1 <= limit <= 100:
            raise ValueError("Invalid pagination")
        song = Playlist(path, arrangement)
        total = len(song.markers)
        return dict(**song.metadata(), markers=song.markers[offset:offset + limit], total=total,
                    next_offset=offset + limit if offset + limit < total else None)

    @tools.tool(live=False)
    def fl_validate_alignment(path: str, clip_id: int, arrangement: int = 0,
                              marker: str | None = None, expected_tick: int | None = None,
                              previous_clip_id: int | None = None, next_clip_id: int | None = None,
                              grid_ticks: int | None = None, require_first_note: bool = False,
                              silent_track: int | None = None) -> dict:
        """Check a saved clip for overlaps and duplicate sources. Anchor its start to a unique
        marker or expected_tick. Optional neighbors must touch exactly, even across tracks.
        Check both edges against grid_ticks and optionally require a MIDI onset at the start.
        silent_track must have no clips from the anchor through this clip's exclusive end.
        Returns up to 50 issues. Positive start offsets mean late.
        """
        song = Playlist(path, arrangement)
        return validate(song, song.get(clip_id), marker, expected_tick, previous_clip_id,
                        next_clip_id, grid_ticks, require_first_note, silent_track)

    @tools.tool(live=False)
    def fl_move_clip_to_tick(path: str, output_path: str, clip_id: int, target_tick: int,
                             expected_start_tick: int, expected_sha256: str, arrangement: int = 0) -> dict:
        """Move one saved FL 26.2 clip into a NEW sibling FLP, preserving length and MIDI.
        Supply the start tick and sha256 from fl_get_playlist_clips. Reject destination
        collisions on the track or with the same source. Open the new copy to hear changes.
        """
        song = Playlist(path, arrangement)
        return move(song, song.get(clip_id), output_path, target_tick, expected_start_tick, expected_sha256)
