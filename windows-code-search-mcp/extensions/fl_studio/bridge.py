"""Local FL Studio IPC. A port alone does not prove that FL answered."""

from __future__ import annotations

import json
import os
from pathlib import Path
import time
import uuid

from .locking import Dispatch, controller_lock, current_dispatch
from .midi import WindowsMidi

SETTINGS = Path.home() / "Documents/Image-Line/FL Studio/Settings"
CONTROLLER = "device_FLStudioMCP.py"


class NoControllerReply(RuntimeError):
    """A trigger was sent, but FL did not reply within the exchange deadline."""


class FLStudioBridge:
    def __init__(self, *, settings=SETTINGS, midi=None, port=None, timeout=3.0):
        self.hardware = settings / "Hardware" / "FLStudioMCP"
        self.piano_script = settings / "Piano roll scripts" / "ComposeWithLLM.pyscript"
        self.midi = midi or WindowsMidi()
        self.port = port or os.getenv("FL_STUDIO_MIDI_PORT") or "FLStudioMCP"
        self.timeout = timeout

    def port_index(self, ports: dict[int, str]) -> int:
        matches = [i for i, name in ports.items() if name.casefold() == self.port.casefold()]
        if len(matches) != 1:
            raise RuntimeError(
                f"Expected one MIDI output named '{self.port}', found {len(matches)}. "
                "Create that port in loopMIDI and enable FL Studio MCP Controller on its FL input."
            )
        return matches[0]

    def connection_info(self, error=None) -> dict:
        return {
            "connected": False,
            "port_name": self.port,
            "available_ports": [],
            "controller_installed": (self.hardware / CONTROLLER).is_file(),
            "piano_roll_installed": self.piano_script.is_file(),
            "error": error,
        }

    def status(self) -> dict:
        status = self.connection_info()
        try:
            ports = self.midi.ports()
            status["available_ports"] = list(ports.values())
            self._exchange(self.port_index(ports), "transport.getStatus", {})
            status["connected"] = True
        except (OSError, RuntimeError, ValueError) as exc:
            status["error"] = str(exc)
        return status

    def send_command(self, action: str, params: dict | None = None) -> dict:
        return self._exchange(self.port_index(self.midi.ports()), action, params or {})

    def _exchange(self, index: int, action: str, params: dict) -> dict:
        if not (self.hardware / CONTROLLER).is_file():
            raise RuntimeError("FL controller is missing. Run extensions/fl_studio/install.py.")
        dispatch = current_dispatch.get() or Dispatch()
        deadline = dispatch.started + self.timeout
        with controller_lock(self.hardware, dispatch, deadline):
            return self._exchange_locked(index, action, params, dispatch, deadline)

    def probe_locked(self, index: int, dispatch: Dispatch, deadline: float) -> None:
        """Readiness probe for a caller already holding the shared controller lock."""
        self._exchange_locked(index, "transport.getStatus", {}, dispatch, deadline)

    def _exchange_locked(self, index, action, params, dispatch: Dispatch, deadline: float) -> dict:
        request_id = uuid.uuid4().hex
        command = self.hardware / "mcp_command.json"
        response = self.hardware / "mcp_response.json"
        temporary = self.hardware / f"{request_id}.tmp"
        payload = {
            "action": action,
            "params": params,
            "id": request_id,
            "expires": time.time() + dispatch.remaining(deadline),
        }
        try:
            temporary.write_text(json.dumps(payload, allow_nan=False), encoding="utf-8")
            dispatch.remaining(deadline)
            temporary.replace(command)
            dispatch.remaining(deadline)
            self.midi.trigger(index)
            while time.monotonic() < deadline:
                try:
                    data = json.loads(response.read_text(encoding="utf-8"))
                except (FileNotFoundError, PermissionError, json.JSONDecodeError):
                    # FL writes in place. A partial document is not a completed response.
                    pass
                else:
                    if data.get("id") == request_id:
                        _remove_owned(response, request_id)
                        if data.get("success") is not True:
                            raise RuntimeError(data.get("error") or f"FL Studio rejected {action}")
                        del data["id"]
                        return data
                time.sleep(0.02)
        finally:
            temporary.unlink(missing_ok=True)
            _remove_owned(command, request_id)
        raise NoControllerReply(
            f"No reply to {action}. Check FL Studio and the FL Studio MCP Controller input. "
            "The command was not retried. Check the project before repeating an edit."
        )


def _remove_owned(path: Path, request_id: str) -> None:
    """Preserve foreign or partially written files from older clients and FL."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(document, dict) and document.get("id") == request_id:
            path.unlink(missing_ok=True)
    except (FileNotFoundError, PermissionError, ValueError):
        pass
