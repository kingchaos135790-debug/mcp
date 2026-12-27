"""Bounded action sequences anchored to a single observed screenshot."""
from __future__ import annotations

from dataclasses import dataclass
from threading import Event
from typing import Annotated, Literal
import time

from pydantic import BaseModel, ConfigDict, Field
from . import native
from .session import capture

MAX_STEPS = 12
MAX_DURATION = 15.0


class StepModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ClickStep(StepModel):
    action: Literal["click"]
    x: int = Field(ge=0)
    y: int = Field(ge=0)
    button: Literal["left", "right", "middle"] = "left"
    clicks: Literal[1, 2] = 1


class TextStep(StepModel):
    action: Literal["type_text"]
    text: str = Field(min_length=1, max_length=1024)


class KeyStep(StepModel):
    action: Literal["key"]
    shortcut: str = Field(min_length=1, max_length=32)


class WaitStep(StepModel):
    action: Literal["wait"]
    milliseconds: int = Field(ge=50, le=2000)


Step = Annotated[ClickStep | TextStep | KeyStep | WaitStep, Field(discriminator="action")]


@dataclass
class BatchResult:
    meta: dict
    png: bytes | None


def run_steps(screen, capture_id, steps, cancelled: Event):
    if not 1 <= len(steps) <= MAX_STEPS:
        raise ValueError(f"Use 1-{MAX_STEPS} actions")
    if sum(s.milliseconds for s in steps if isinstance(s, WaitStep)) > 6000:
        raise ValueError("Total wait time cannot exceed 6000 ms")
    frame = screen.consume(capture_id)
    # Validate every step before sending any input.
    for step in steps:
        if isinstance(step, ClickStep):
            frame.point(step.x, step.y)
        elif isinstance(step, KeyStep):
            native.parse_shortcut(step.shortcut)
        elif isinstance(step, TextStep):
            native.validate_text(step.text)
    deadline = min(frame.expires, time.monotonic() + MAX_DURATION)
    focus = frame.focus
    results = []
    failed = None
    error = None

    def check():
        if cancelled.is_set():
            raise RuntimeError("Batch cancelled; inspect current screen before continuing")
        if time.monotonic() >= deadline:
            raise TimeoutError("Batch deadline expired; inspect current screen before continuing")

    def verify_focus():
        check()
        native.require_input()
        if native.geometry() != frame.geometry or native.foreground() != frame.foreground:
            raise RuntimeError("Foreground or geometry changed; inspect a new screenshot")
        if not focus or not focus[0] or focus[1] != frame.foreground[1] or native.keyboard_focus() != focus:
            raise RuntimeError("Keyboard focus changed or is unavailable; inspect a new screenshot")

    for index, step in enumerate(steps):
        try:
            check()
            if isinstance(step, ClickStep):
                result = screen.click_frame(frame, step.x, step.y, step.button, step.clicks,
                                            check=check, foreground_only=True)
                # Only a verified click may establish a new keyboard focus.
                # Next actions still check the original foreground and geometry.
                results.append({"step": index, "action": step.action, **result})
                # SendInput queues events; allow the target to process focus before
                # relying on it. Stop before subsequent input on cancellation.
                cancelled.wait(0.10)
                with native.physical_pixels():
                    try:
                        focus = native.keyboard_focus()
                    except RuntimeError:
                        focus = None
            elif isinstance(step, WaitStep):
                if cancelled.wait(step.milliseconds / 1000):
                    check()
                check()
                results.append({"step": index, "action": step.action})
            else:
                with native.physical_pixels():
                    if isinstance(step, TextStep):
                        sent = native.type_text(step.text, verify_focus)
                    else:
                        sent = native.shortcut(native.parse_shortcut(step.shortcut), verify_focus)
                results.append({"step": index, "action": step.action, "events_sent": sent})
        except Exception as exc:
            failed, error = index, str(exc)
            break

    meta = {"status": "completed" if failed is None else "blocked",
            "completed_steps": len(results), "requested_steps": len(steps),
            "failed_step": failed, "error": error, "results": results,
            "verify_outcome": True,
            "note": "Inputs accepted are not proof of the UI outcome. A blocked step may have partially applied; do not blindly retry."}
    png = None
    if not cancelled.is_set():
        try:
            final_frame, png = capture(max(320, frame.rendered[0]), max(240, frame.rendered[1]))
            meta["capture"] = screen.save(final_frame)
        except Exception as exc:
            meta["capture_error"] = str(exc)
    return BatchResult(meta, png)
