"""Keep background resources owned by the batch until its result is returned."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar


class DispatchScope:
    def __init__(self):
        self._resources: list[tuple[Callable[[], None], Callable[[], bool]]] = []

    @contextmanager
    def activate(self):
        token = _current.set(self)
        try:
            yield
        finally:
            _current.reset(token)

    def ready(self):
        return all(is_ready() for _, is_ready in self._resources)

    def abandon(self):
        while self._resources:
            stop, _ = self._resources.pop()
            stop()


_current: ContextVar[DispatchScope | None] = ContextVar("pending_tool_resources", default=None)


def track_background(stop: Callable[[], None], is_ready: Callable[[], bool]):
    """Opt in to stop on abandoned calls and check readiness before dependent dispatch."""
    scope = _current.get()
    if scope is not None:
        scope._resources.append((stop, is_ready))
