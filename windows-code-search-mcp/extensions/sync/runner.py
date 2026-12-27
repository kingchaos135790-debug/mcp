"""Schedule local FastMCP calls. Times are dispatch measurements, not device acknowledgments."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
import json
import re
import time
from uuid import uuid4

from fastmcp.exceptions import ToolError
from fastmcp.tools.tool import ToolResult
from mcp.types import TextContent

from extensions.dispatch_scope import DispatchScope
from session_context import get_current_chat_session_id
from .plan import prepare

NS_PER_MS = 1_000_000
MAX_REPORTS = 64
MAX_MEDIA_CHARS = 8_000_000
REPORT_TTL = 600


# These core tools return JSON envelopes as strings. Never interpret file
# contents, terminal text, or arbitrary third-party text as an envelope.
_JSON_TOOLS = {
    "list_indexed_repositories", "add_indexed_repository", "remove_indexed_repository",
    "replace_range_or_anchor", "multi_anchor_file_edit", "get_file_range",
    "get_multiple_file_ranges", "hybrid_code_search", "batch_code_search", "server_health",
}


def _outcome(result, spec):
    value = result.structured_content
    if value is None:
        value = "\n".join(c.text for c in result.content if c.type == "text")
    tool_name = spec.tool_name if not spec.toolset else None
    output = value.get("result") if isinstance(value, dict) else value
    envelope = value
    if tool_name in _JSON_TOOLS and isinstance(output, str):
        try:
            envelope = json.loads(output)
        except ValueError:
            return "reported_failure", value
    if isinstance(envelope, dict) and (
        envelope.get("status") in ("blocked", "failed", "cancelled", "error", "stopping")
        or any(envelope.get(k) is False for k in ("ok", "success", "connected", "ready"))
        or envelope.get("isError") is True or envelope.get("error_code") or envelope.get("error")
    ):
        return "reported_failure", value
    if tool_name == "FileSystem" and re.match(r"^Error(?: [^:\r\n]{1,60})?:", str(output)):
        return "reported_failure", value
    if tool_name == "PowerShell":
        match = re.search(r"Status Code:\s*(-?\d+)\s*$", str(output))
        if not match or int(match[1]):
            return "reported_failure", value
    return "returned", value


def _render(report, outputs):
    blocks, rows = [], []
    media_budget = MAX_MEDIA_CHARS
    text_budget = max(800, 7800 // len(outputs))
    for timing, (value, media) in zip(report["actions"], outputs):
        row = dict(timing)
        if value is not None:
            encoded = json.dumps(value, ensure_ascii=False, default=str)
            if len(encoded) > text_budget:
                row.update(result_preview=encoded[:text_budget], truncated=True)
            else:
                row["result"] = value
        for block in media:
            size = len(block.model_dump_json())
            if size <= media_budget:
                row.setdefault("media_indices", []).append(len(blocks))
                blocks.append(block)
                media_budget -= size
            else:
                row["media_omitted"] = True
        rows.append(row)
    data = {**report, "actions": rows}
    return ToolResult(
        content=[TextContent(type="text", text=json.dumps(data, ensure_ascii=False)), *blocks],
        structured_content=data,
    )


class Runner:
    def __init__(self):
        self.resolve = None
        self._reports = OrderedDict()

    def clear(self):
        self._reports.clear()

    def report(self, run_id):
        entry = self._reports.get(run_id)
        if (entry is None or entry[0] != get_current_chat_session_id()
                or entry[1] < time.monotonic()):
            raise ToolError("Unknown or expired timing report")
        return entry[2]

    async def run(self, actions, lead_ms):
        bound = await prepare(self.resolve, actions, lead_ms)
        scopes = [DispatchScope() for _ in bound]
        try:
            return await self._execute(bound, lead_ms, scopes)
        except BaseException:
            # An abandoned batch cannot deliver the handles needed for cleanup.
            for scope in scopes:
                scope.abandon()
            raise

    async def _execute(self, bound, lead_ms, scopes):
        run_id = uuid4().hex
        target = time.perf_counter_ns() + lead_ms * NS_PER_MS
        timings = [{"index": i, "toolset": item.spec.toolset, "tool_name": item.spec.tool_name}
                   for i, item in enumerate(bound)]
        outputs = [(None, ()) for _ in bound]
        done = [asyncio.Event() for _ in bound]

        async def invoke(i):
            row, item = timings[i], bound[i]
            spec = item.spec
            try:
                for dep in spec.after:
                    await done[dep].wait()
                    if timings[dep]["status"] != "returned":
                        row.update(status="skipped", failed_dependency=dep)
                        return
                base = max((timings[d]["end_ns"] for d in spec.after), default=target)
                scheduled = base + spec.offset_ms * NS_PER_MS
                row["target_ns"] = scheduled
                while (remaining := scheduled - time.perf_counter_ns()) > 0:
                    await asyncio.sleep(remaining / 1e9)
                # Check for caller cancellation even when a deadline is already due.
                await asyncio.sleep(0)
                for dep in spec.after:
                    if not scopes[dep].ready():
                        row.update(status="skipped", failed_dependency=dep, reason="resource_no_longer_ready")
                        return
                row["dispatch_ns"] = start = time.perf_counter_ns()
                row["late_ms"] = round((start - scheduled) / NS_PER_MS, 3)
                with scopes[i].activate():
                    result = await item.server.call_tool(spec.tool_name, spec.arguments)
                row["end_ns"] = time.perf_counter_ns()
                row["status"], value = _outcome(result, spec)
                outputs[i] = value, [c for c in result.content if c.type != "text"]
            except asyncio.CancelledError:
                row["status"] = "cancelled"
                raise
            except Exception as exc:
                row["status"] = "error"
                outputs[i] = ({"error": str(exc)[:500]}, ())
            finally:
                row.setdefault("end_ns", time.perf_counter_ns())
                if "dispatch_ns" in row:
                    row["elapsed_ms"] = round((row["end_ns"] - row["dispatch_ns"]) / NS_PER_MS, 3)
                if row["status"] != "returned":
                    scopes[i].abandon()
                done[i].set()

        # Structured cancellation: no new queued actions survive a cancelled RPC.
        async with asyncio.TaskGroup() as tasks:
            for i in range(len(bound)):
                tasks.create_task(invoke(i))
        starts = [r["dispatch_ns"] for r in timings if "dispatch_ns" in r]
        report = {
            "run_id": run_id, "clock": "perf_counter_ns", "target_ns": target,
            "dispatch_span_ms": round((max(starts) - min(starts)) / NS_PER_MS, 3) if starts else None,
            "status": "completed" if all(t["status"] == "returned" for t in timings) else "partial",
            "actions": timings,
            "note": "Times measure tool dispatch, including any intentional offsets. Check results for actual effects.",
        }
        self._reports[run_id] = (get_current_chat_session_id(), time.monotonic()+REPORT_TTL, report)
        while len(self._reports) > MAX_REPORTS:
            self._reports.popitem(last=False)
        return _render(report, outputs)
