"""Deadline and cancellation across the async tool queue and synchronous MIDI worker."""

from contextlib import contextmanager
from contextvars import ContextVar
import errno
import os
from pathlib import Path
from threading import Event
import time

QUEUE_TIMEOUT = 3.0


class Dispatch:
    def __init__(self):
        self.started = time.monotonic()
        self.cancelled = Event()

    def remaining(self, deadline: float) -> float:
        if self.cancelled.is_set():
            raise RuntimeError("FL request cancelled before dispatch.")
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("FL request expired before dispatch.")
        return left

    def invoke(self, fn, args, kwargs):
        token = current_dispatch.set(self)
        try:
            self.remaining(self.started + QUEUE_TIMEOUT)
            return fn(*args, **kwargs)
        finally:
            current_dispatch.reset(token)


current_dispatch: ContextVar[Dispatch | None] = ContextVar("fl_dispatch", default=None)


def _try_lock(stream):
    if os.name == "nt":
        import msvcrt

        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)


@contextmanager
def controller_lock(hardware: Path, dispatch: Dispatch, deadline: float):
    """Keep a stable lock file. Closing the handle releases the OS lock even on exit."""
    with (hardware / "mcp_command.lock").open("a+b") as stream:
        while True:
            remaining = dispatch.remaining(deadline)
            try:
                _try_lock(stream)
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                dispatch.cancelled.wait(min(remaining, 0.02))
        dispatch.remaining(deadline)
        yield


@contextmanager
def studio_launch():
    """Prevent interactive startup racing a command-line render on this desktop."""
    if os.name != "nt":
        yield
        return
    import win32event

    mutex = win32event.CreateMutex(None, False, r"Local\WindowsMCP.FLStudio.Launch")
    try:
        if win32event.WaitForSingleObject(mutex, 0) == win32event.WAIT_TIMEOUT:
            raise RuntimeError("Wait for FL Studio startup or command-line rendering to finish.")
        try:
            yield
        finally:
            win32event.ReleaseMutex(mutex)
    finally:
        mutex.Close()
