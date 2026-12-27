"""Asset discovery, MIDI arrangements, file analysis, audio previews and rendering."""
from pathlib import Path
import math
import json
import tempfile

from fastmcp.tools.tool import ToolResult
from mcp.types import AudioContent, TextContent

from ..media.files import AUDIO_EXT, existing, list_assets, local_path
from ..media.midi_file import make_midi
from ..media.process import ANALYSIS_PYTHON, analyze_file, render_file, run_owned


def register_media_tools(tools):
    @tools.tool()
    def fl_get_music_assets(query: str = "", kind: str = "all", offset: int = 0, limit: int = 20) -> dict:
        """Find local audio, MIDI, presets or projects in the configured music library. Follow next_offset."""
        return list_assets(query, kind, offset, limit)

    @tools.tool()
    def fl_create_midi_arrangement(path: str, bpm: float, tracks: list[dict]) -> dict:
        """Write a new type-1 MIDI file with separate tracks, note times in quarter notes and MIDI CC.

        Each track accepts name, channel (0-15), program (0-127), notes ({midi,time,duration,velocity}
        with integer 1-127 velocity) and controllers ({time,cc,value}). Absolute times arrange the
        full song. Import the MIDI into FL Studio with its MIDI import dialog; it does not place
        native FL clips or choose plugins. Existing files are never overwritten.
        """
        return make_midi(path,bpm,tracks)

    @tools.tool()
    def fl_create_audio_arrangement(output_dir: str, bpm: float, beats: float, tracks: list[dict]) -> dict:
        """Build equal-length WAV stems for manual import together at Playlist bar 1 from existing local audio.
        Each track has name and clips ({path,start_beat,duration_seconds,source_start?,gain_db?}).
        Creates a new directory and a reusable arrangement JSON. No existing files overwritten.
        """
        dest = local_path(output_dir)
        if dest.exists():
            raise ValueError("Provide a new absolute local output directory")
        if not 1 <= len(tracks) <= 16:
            raise ValueError("Use 1-16 tracks")
        if any(not isinstance(t.get("clips"), list) or not 1 <= len(t["clips"]) <= 250 for t in tracks):
            raise ValueError("Use 1-250 clips per stem")
        if sum(len(t["clips"]) for t in tracks) > 1000:
            raise ValueError("Too many clips")
        if not ANALYSIS_PYTHON.is_file():
            raise RuntimeError("Audio-analysis runtime is not installed.")
        tracks = [{**t, "clips": [{**c, "path": str(existing(c["path"], AUDIO_EXT))}
                                  for c in t["clips"]]} for t in tracks]
        spec={"output_dir":str(dest),"bpm":bpm,"beats":beats,"tracks":tracks}
        with tempfile.TemporaryDirectory() as tmp:
            request=Path(tmp)/"arrange.json"
            request.write_text(json.dumps(spec,allow_nan=False),encoding="utf-8")
            return json.loads(run_owned([ANALYSIS_PYTHON,Path(__file__).parents[1]/"media"/"stems_worker.py",request],180))

    @tools.tool()
    def fl_get_audio_analysis(path: str, max_seconds: int = 120, musical: bool = True) -> dict:
        """Analyze a local rendered audio file: duration, dBFS, clipping, LUFS, estimated BPM and pitch classes."""
        return analyze_file(existing(path,AUDIO_EXT),max_seconds,musical)

    @tools.tool()
    def fl_get_audio_preview(path: str, start_seconds: float = 0, duration_seconds: float = 8) -> ToolResult:
        """Return a short mono WAV excerpt as actual MCP audio (client support varies)."""
        if not math.isfinite(start_seconds) or start_seconds<0 or not .1<=duration_seconds<=15:
            raise ValueError("Invalid preview range")
        target=existing(path,AUDIO_EXT)
        if not ANALYSIS_PYTHON.is_file():
            raise RuntimeError("Audio-analysis runtime is not installed.")
        worker=Path(__file__).parents[1]/"media"/"preview_worker.py"
        data=run_owned([ANALYSIS_PYTHON,worker,target,str(start_seconds),str(duration_seconds)],30).strip()
        return ToolResult(content=[
            TextContent(type="text",text=f"Audio preview at {start_seconds}s from {target.name}"),
            AudioContent(type="audio",data=data,mimeType="audio/wav"),
        ])

    @tools.tool()
    def fl_render_project(path: str, timeout_seconds: int = 180) -> dict:
        """Render a saved FLP to a new adjacent WAV via FL's official command-line mode. FL must be closed."""
        return render_file(existing(path,{".flp"}),timeout_seconds)
