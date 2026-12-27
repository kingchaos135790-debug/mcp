"""Piano roll tools adapted from karl-andres/fl-studio-mcp (MIT)."""

from __future__ import annotations

from contextlib import contextmanager
import json
import math
from pathlib import Path
import time
from uuid import uuid4

from ..bridge import SETTINGS
from ..trigger import send_shortcut

SCRIPTS = SETTINGS / "Piano roll scripts"
REQUEST = "mcp_request.json"
RESPONSE = "mcp_response.json"
STATE = "piano_roll_state.json"
SCRIPT = "ComposeWithLLM.pyscript"
TIMEOUT = 3.0


def _read(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


@contextmanager
def _queue_lock():
    # Only Windows MCP writes the queue. Serialize writers across local processes.
    import msvcrt

    SCRIPTS.mkdir(parents=True, exist_ok=True)
    with (SCRIPTS / "mcp_request.lock").open("a+b") as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        yield


def _number(value, name: str):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError(f"{name} must be a finite nonnegative number")
    return value


def _validate(request: dict):
    if not isinstance(request, dict):
        raise ValueError("Invalid Piano roll request")
    action = request.get("action")
    if action in ("clear", "refresh"):
        return
    if action not in ("add_notes", "add_chord", "delete_notes"):
        raise ValueError("Invalid Piano roll action")
    notes = request.get("notes")
    if not isinstance(notes, list) or not notes:
        raise ValueError("Provide at least one note")
    for note in notes:
        if not isinstance(note, dict) or type(note.get("midi")) is not int or not 0 <= note["midi"] <= 127:
            raise ValueError("Each note needs an integer midi pitch from 0 to 127")
        if action == "delete_notes":
            _number(note.get("time"), "time")
            continue
        if action == "add_chord":
            _number(request.get("time", 0), "time")
            _number(note.get("offset", 0), "offset")
        else:
            _number(note.get("time", note.get("offset", 0)), "time")
        if not _number(note.get("duration", request.get("duration")), "duration"):
            raise ValueError("duration must be positive")
        if _number(note.get("velocity", 0.8), "velocity") > 1:
            raise ValueError("velocity must be between 0 and 1")


def _pending() -> list[dict]:
    queue = _read(SCRIPTS / REQUEST, [])
    if isinstance(queue, dict):
        queue = [queue]
    if not isinstance(queue, list) or any(not isinstance(item, dict) for item in queue):
        raise ValueError("Invalid Piano roll queue. Inspect it before clearing.")
    last = _read(SCRIPTS / "mcp_consumed.json")
    if last:
        for i, item in enumerate(queue):
            if item.get("request_id") == last:
                return queue[i + 1:]
    return queue


def _append(batch: list[dict]) -> str:
    request_id = uuid4().hex
    batch[-1]["request_id"] = request_id
    path = SCRIPTS / REQUEST
    with _queue_lock():
        queue = _pending() + batch
        for item in queue:
            _validate(item)
        temp = path.with_suffix(".tmp")
        try:
            temp.write_text(json.dumps(queue, allow_nan=False), encoding="utf-8")
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)
    return request_id


def _submit(batch: list[dict], auto_trigger: bool) -> str:
    request_id = _append(batch)
    manual = "Run ComposeWithLLM from the target Piano roll's Tools menu."
    if not auto_trigger:
        return f"Queued. {manual}"
    if not (SCRIPTS / SCRIPT).is_file():
        return f"Queued. Install {SCRIPT} first."
    previous = _read(SCRIPTS / RESPONSE, {})
    reason = send_shortcut(previous.get("pid") if isinstance(previous, dict) else None)
    if reason:
        return f"Queued. {reason} {manual}"
    deadline = time.monotonic() + TIMEOUT
    while time.monotonic() < deadline:
        try:
            result = _read(SCRIPTS / RESPONSE)
        except (OSError, json.JSONDecodeError):
            result = None
        if isinstance(result, dict) and result.get("request_id") == request_id:
            if result.get("status") != "success":
                raise RuntimeError(f"ComposeWithLLM failed. Check the score before retrying. {result.get('message')}")
            return f"ComposeWithLLM confirmed {result['notes_added']} added and {result['notes_deleted']} deleted."
        time.sleep(0.05)
    return "No matching ComposeWithLLM reply. Check the score and pending queue before retrying."


def register_piano_roll_tools(mcp) -> None:
    @mcp.tool()
    def fl_send_notes(notes: list[dict], mode: str = "add", auto_trigger: bool = True) -> str:
        """Queue notes in the open FL Studio Piano roll. Use mode 'add' or 'replace' (clears all first).

        Each note needs midi (0-127) and duration in quarter notes. Optional time is a
        quarter-note offset (default 0), velocity is 0-1 (default 0.8). Auto-trigger
        repeats the last Piano roll script, which must be ComposeWithLLM.
        """
        if mode not in ("add", "replace"):
            raise ValueError("mode must be 'add' or 'replace'")
        batch = [{"action": "clear"}] if mode == "replace" else []
        batch.append({"action": "add_notes", "notes": notes})
        return _submit(batch, auto_trigger)

    @mcp.tool()
    def fl_send_chord(
        midi_notes: list[int],
        time: float = 0,
        duration: float = 1.0,
        velocity: float = 0.8,
        auto_trigger: bool = True,
    ) -> str:
        """Queue simultaneous pitches (0-127) in the open Piano roll. Times use quarter notes.
        Auto-trigger repeats the last script, which must be ComposeWithLLM.
        """
        notes = [{"midi": pitch, "velocity": velocity} for pitch in midi_notes]
        request = {"action": "add_chord", "time": time, "duration": duration, "notes": notes}
        return _submit([request], auto_trigger)

    @mcp.tool()
    def fl_delete_notes(notes: list[dict], auto_trigger: bool = True) -> str:
        """Queue deletion of notes matching midi and time (in quarter notes).
        Auto-trigger repeats the last Piano roll script, which must be ComposeWithLLM.
        """
        return _submit([{"action": "delete_notes", "notes": notes}], auto_trigger)

    @mcp.tool()
    def fl_clear_piano_roll(auto_trigger: bool = True) -> str:
        """Queue deletion of every note in the open Piano roll.
        Auto-trigger repeats the last script, which must be ComposeWithLLM.
        """
        return _submit([{"action": "clear"}], auto_trigger)

    @mcp.tool()
    def fl_get_piano_roll_state() -> dict:
        """Read the last Piano roll snapshot. Run ComposeWithLLM to refresh it."""
        state = _read(SCRIPTS / STATE)
        if state is None:
            return {"error": "Run ComposeWithLLM in the target Piano roll first."}
        names = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
        for note in state["notes"]:
            octave, pitch = divmod(note["midi"], 12)
            note["note_name"] = f"{names[pitch]}{octave - 1}"
        return state

    @mcp.tool()
    def fl_clear_request_queue() -> str:
        """Discard pending Piano roll requests without applying them."""
        with _queue_lock():
            (SCRIPTS / REQUEST).unlink(missing_ok=True)
        return "Request queue cleared."

    @mcp.tool()
    def fl_trigger_script() -> str:
        """Apply pending requests and refresh the snapshot via Ctrl+Alt+Y.
        This repeats the last Piano roll script, which must be ComposeWithLLM.
        """
        return _submit([{"action": "refresh"}], True)

    @mcp.tool()
    def fl_get_piano_roll_info() -> dict:
        """Check Piano roll paths, script installation, and queue and snapshot presence."""
        return {
            "platform": "Windows",
            "auto_trigger_supported": (SCRIPTS / SCRIPT).is_file(),
            "trigger_keystroke": "Ctrl+Alt+Y",
            "trigger_requirement": "Keep FL Studio in front with ComposeWithLLM as the last Piano roll script.",
            "scripts_dir": str(SCRIPTS),
            "script_installed": (SCRIPTS / SCRIPT).is_file(),
            "request_file": str(SCRIPTS / REQUEST),
            "state_file": str(SCRIPTS / STATE),
            "request_file_exists": (SCRIPTS / REQUEST).exists(),
            "pending_requests": len(_pending()),
            "state_file_exists": (SCRIPTS / STATE).exists(),
        }
