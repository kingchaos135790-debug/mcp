"""On-demand startup of the desktop session for live FL Studio tools."""
from __future__ import annotations

import time

from .bridge import CONTROLLER, FLStudioBridge, NoControllerReply
from .desktop import DesktopApps
from .locking import Dispatch, controller_lock, current_dispatch, studio_launch


STARTUP_TIMEOUT = 35.0
PORT_TIMEOUT = 10.0
PROBE_TIMEOUT = 0.6
POLL_INTERVAL = 0.15
READY_TTL = 5.0


class FLStartup:
    def __init__(self, bridge: FLStudioBridge, apps=None):
        self.bridge = bridge
        self.apps = apps or DesktopApps()
        self._verified = None
        self._expires = 0.0

    def _port(self):
        ports = self.bridge.midi.ports()
        if not any(name.casefold() == self.bridge.port.casefold() for name in ports.values()):
            return None
        return self.bridge.port_index(ports)  # Never accept duplicate names.

    def _studio(self, expected=None):
        pids = self.apps.running("FL Studio")
        if len(pids) > 1:
            raise RuntimeError("Multiple FL Studio instances are open. Keep only the intended project open.")
        pid = next(iter(pids), None)
        if expected is not None and expected != pid:
            raise RuntimeError("FL Studio closed or changed during startup. No user command sent.")
        return pid

    def _wait_for_port(self, dispatch, deadline):
        if self._port() is not None:
            return
        if not self.apps.running("loopMIDI"):
            dispatch.remaining(deadline)
            self.apps.launch("loopMIDI")
        end = min(deadline, time.monotonic() + PORT_TIMEOUT)
        while self._port() is None:
            if time.monotonic() >= end:
                raise RuntimeError(
                    f"loopMIDI did not expose '{self.bridge.port}'. Create that exact port in "
                    "loopMIDI and enable it as an FL Studio MCP Controller input."
                )
            dispatch.cancelled.wait(min(POLL_INTERVAL, dispatch.remaining(deadline)))

    def _wait_for_controller(self, dispatch, deadline, pid):
        bridge = self.bridge
        launched = pid is None
        if launched:
            dispatch.remaining(deadline)
            self.apps.launch("FL Studio")
        dismissed = False
        while time.monotonic() < deadline:
            dispatch.remaining(deadline)
            pid = self._studio(pid)
            if pid:
                if launched and not dismissed:
                    dismissed = self.apps.dismiss_welcome(pid)
                port = bridge.port_index(bridge.midi.ports())
                try:
                    bridge.probe_locked(port, dispatch, min(deadline, time.monotonic() + PROBE_TIMEOUT))
                except NoControllerReply:
                    pass
                else:
                    dispatch.remaining(deadline)
                    self._verified = (self._studio(pid), port, self.apps.running("loopMIDI"))
                    self._expires = time.monotonic() + READY_TTL
                    return
            dispatch.cancelled.wait(min(POLL_INTERVAL, max(0, deadline - time.monotonic())))
        raise RuntimeError(
            f"FL Studio did not respond on '{bridge.port}'. Check for startup dialogs and "
            "enable the FL Studio MCP Controller in MIDI settings. No user command sent."
        )

    def ensure(self):
        """Only retry a read-only handshake. Never restart an open app."""
        bridge = self.bridge
        if not (bridge.hardware / CONTROLLER).is_file():
            raise RuntimeError("FL controller is missing. Run extensions/fl_studio/install.py.")
        dispatch = current_dispatch.get() or Dispatch()
        deadline = dispatch.started + STARTUP_TIMEOUT
        pid = self._studio()
        if pid and time.monotonic() < self._expires:
            if self._verified == (pid, self._port(), self.apps.running("loopMIDI")):
                return
        self._verified = None
        # Serialize startup across MCP processes using the same lock as every MIDI
        # exchange. Recheck both applications after acquiring it.
        with controller_lock(bridge.hardware, dispatch, deadline), studio_launch():
            pid = self._studio(pid)
            self._wait_for_port(dispatch, deadline)
            self._wait_for_controller(dispatch, deadline, self._studio(pid))
