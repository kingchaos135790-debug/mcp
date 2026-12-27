"""Serialize guarded desktop actions across the two integration toolsets."""
from contextlib import contextmanager
from threading import Lock
import time

_GATE = Lock()


@contextmanager
def desktop_gate(cancelled=None, timeout=5):
    deadline = time.monotonic() + timeout
    while True:
        if cancelled is not None and cancelled.is_set():
            raise RuntimeError("Desktop request cancelled before input")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Desktop input is busy; capture again")
        if _GATE.acquire(timeout=min(remaining, 0.05)):
            break
    try:
        if cancelled is not None and cancelled.is_set():
            raise RuntimeError("Desktop request cancelled before input")
        yield
    finally:
        _GATE.release()
