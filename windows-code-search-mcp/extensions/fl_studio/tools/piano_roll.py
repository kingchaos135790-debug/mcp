"""Piano roll tools adapted from karl-andres/fl-studio-mcp (MIT)."""

from __future__ import annotations

from contextlib import contextmanager
import json
import math
from pathlib import Path
import time
from uuid import uuid4

from ..bridge import SETTINGS
from ..locking import QUEUE_TIMEOUT, current_dispatch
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
    if not isinstance(queue, list) or any(not isinstance(item, dict) for item in queue):
        raise ValueError("Invalid Piano roll queue. Inspect it before clearing.")
    last = _read(SCRIPTS / "mcp_consumed.json")
    failed = _read(SCRIPTS / "mcp_failed.json", {}).get("request_id")
    for i in reversed(range(len(queue))):
        key = queue[i].get("request_id")
        if key and key in (last, failed):
            return queue[i + 1:]
    return queue


def _store(queue: list[dict]) -> None:
    path = SCRIPTS / REQUEST
    temp = path.with_suffix(".tmp")
    try:
        temp.write_text(json.dumps(queue, allow_nan=False), encoding="utf-8")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _guard(bridge, snapshot_id: str | None) -> dict:
    state = _read(SCRIPTS / STATE, {})
    if not snapshot_id or state.get("snapshot_id") != snapshot_id or not state.get("target"):
        raise ValueError("Refresh ComposeWithLLM and pass the current fl_get_piano_roll_state snapshot_id.")
    target = bridge.send_command("piano.getTarget").get("target")
    if not target or state["target"] != target:
        raise ValueError("Piano roll target changed. Refresh ComposeWithLLM in the intended roll.")
    return {"snapshot_id": snapshot_id, "target": target}


def _check_dispatch():
    dispatch = current_dispatch.get()
    if dispatch is not None:
        dispatch.remaining(dispatch.started + QUEUE_TIMEOUT)


def _append(batch: list[dict], auto_trigger: bool, bridge, snapshot_id) -> dict:
    for item in batch:
        _validate(item)
    request = {"request_id": uuid4().hex, "operations": batch}
    with _queue_lock():
        queue = _pending()
        if any("operations" not in row for row in queue):
            raise ValueError("Legacy queue. Inspect and clear it before submitting new requests.")
        if auto_trigger and batch[0]["action"] != "refresh" and any("target" in row for row in queue):
            raise ValueError("Pending destructive request. Apply it explicitly or clear the queue first.")
        if any(item["action"] in ("clear", "delete_notes") for item in batch):
            if queue:
                raise ValueError("Apply or clear pending requests and refresh the snapshot before deleting.")
            request.update(_guard(bridge, snapshot_id))
            request["expires"] = time.time() + (TIMEOUT if auto_trigger else 60)
        _check_dispatch()
        _store(queue + [request])
    return request


def _withdraw(request: dict) -> None:
    # Only remove our own unconfirmed operation, never a later submission.
    with _queue_lock():
        queue = _pending()
        kept = [item for item in queue if item["request_id"] != request["request_id"]]
        if len(kept) != len(queue):
            _store(kept)


def _submit(batch: list[dict], auto_trigger: bool, bridge=None, snapshot_id=None) -> str:
    request = _append(batch, auto_trigger, bridge, snapshot_id)
    manual = "Run ComposeWithLLM from the target Piano roll's Tools menu."
    if not auto_trigger:
        return f"Queued. {manual}"
    try:
        _check_dispatch()
        if not (SCRIPTS / SCRIPT).is_file():
            reason = f"Install {SCRIPT} first."
        else:
            previous = _read(SCRIPTS / RESPONSE, {})
            reason = send_shortcut(previous.get("pid") if isinstance(previous, dict) else None)
        if reason:
            if "target" in request:
                raise RuntimeError(f"Destructive edit withdrawn. {reason}")
            return f"Queued. {reason} {manual}"
        deadline = time.monotonic() + TIMEOUT
        while time.monotonic() < deadline:
            try:
                result = _read(SCRIPTS / RESPONSE)
            except (OSError, json.JSONDecodeError):
                result = None
            if isinstance(result, dict) and result.get("request_id") == request["request_id"]:
                if result.get("status") != "success":
                    raise RuntimeError(f"ComposeWithLLM failed. Check the score before retrying. {result.get('message')}")
                return f"ComposeWithLLM confirmed {result['notes_added']} added and {result['notes_deleted']} deleted."
            time.sleep(0.05)
        if "target" in request:
            raise RuntimeError("No matching reply. Check the score before retrying the destructive edit.")
        return "No matching ComposeWithLLM reply. Check the score and pending queue before retrying."
    except Exception:
        _withdraw(request)
        raise


def register_piano_roll_tools(mcp, bridge) -> None:
    @mcp.tool()
    def fl_send_notes(
        notes: list[dict], mode: str = "add", auto_trigger: bool = True, snapshot_id: str | None = None,
    ) -> str:
        """Queue notes in the open FL Studio Piano roll. Use mode 'add' or 'replace' (replaces the whole score).

        Replace requires snapshot_id from fl_get_piano_roll_state. Read all pages first.
        Each note needs midi (0-127) and duration in quarter notes. Optional time is a
        quarter-note offset (default 0), velocity is 0-1 (default 0.8). Auto-trigger
        repeats the last Piano roll script, which must be ComposeWithLLM.
        """
        if mode not in ("add", "replace"):
            raise ValueError("mode must be 'add' or 'replace'")
        batch = [{"action": "clear"}] if mode == "replace" else []
        batch.append({"action": "add_notes", "notes": notes})
        return _submit(batch, auto_trigger, bridge, snapshot_id)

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
    def fl_delete_notes(notes: list[dict], snapshot_id: str, auto_trigger: bool = True) -> str:
        """Queue deletion of notes matching midi and time (in quarter notes).
        Pass snapshot_id from fl_get_piano_roll_state. Auto-trigger repeats ComposeWithLLM.
        """
        return _submit([{"action": "delete_notes", "notes": notes}], auto_trigger, bridge, snapshot_id)

    @mcp.tool()
    def fl_clear_piano_roll(snapshot_id: str, auto_trigger: bool = True) -> str:
        """Queue deletion of every note in the open Piano roll.
        Pass snapshot_id from fl_get_piano_roll_state. Auto-trigger repeats ComposeWithLLM.
        """
        return _submit([{"action": "clear"}], auto_trigger, bridge, snapshot_id)

    @mcp.tool(live=False)
    def fl_get_piano_roll_state(offset: int = 0, limit: int = 20, snapshot_id: str | None = None) -> dict:
        """Read a snapshot page. Pass snapshot_id and next_offset as offset for subsequent pages.

        Refresh with ComposeWithLLM first. Read all pages before editing. Clear, delete and
        replace require this snapshot_id and a matching live project, pattern and channel.
        """
        if offset < 0 or not 1 <= limit <= 25:
            raise ValueError("Use a nonnegative offset and a limit from 1 to 25.")
        state = _read(SCRIPTS / STATE)
        if not state or not state.get("snapshot_id"):
            raise ValueError("Run the updated ComposeWithLLM in the target Piano roll first.")
        if (offset or snapshot_id is not None) and snapshot_id != state["snapshot_id"]:
            raise ValueError("Snapshot changed or snapshot_id missing. Start at offset 0 again.")
        total = len(state["notes"])
        if state["noteCount"] != total or offset > total:
            raise ValueError("Invalid snapshot or offset. Refresh the Piano roll.")
        end = min(total, offset + limit)
        notes = state["notes"][offset:end]
        names = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
        for note in notes:
            octave, pitch = divmod(note["midi"], 12)
            note["note_name"] = f"{names[pitch]}{octave - 1}"
        return {
            **state, "notes": notes, "offset": offset, "returned": len(notes),
            "next_offset": end if end < total else None, "complete": offset == 0 and end == total,
        }

    @mcp.tool(live=False)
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

    @mcp.tool(live=False)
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
            "last_failed_request": _read(SCRIPTS / "mcp_failed.json", {}).get("request_id"),
            "state_file_exists": (SCRIPTS / STATE).exists(),
        }
