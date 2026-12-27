"""Best-effort synchronization across ordinary core tools and private toolsets."""
from __future__ import annotations

from typing import Annotated

from fastmcp.tools.tool import ToolResult
from mcp.types import ToolAnnotations
from pydantic import Field

from .plan import Action, TimedAction, MAX_ACTIONS, MAX_DELAY_MS
from .runner import Runner

Actions = Annotated[list[Action], Field(min_length=1, max_length=MAX_ACTIONS)]
TimedActions = Annotated[list[TimedAction], Field(min_length=1, max_length=MAX_ACTIONS)]
Delay = Annotated[int, Field(strict=True, ge=0, le=MAX_DELAY_MS)]
MUTATING = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False,
                           openWorldHint=True)


class SyncExtension:
    def __init__(self):
        self.runner = Runner()

    def bind_tool_resolver(self, resolve):
        self.runner.resolve = resolve

    def register(self, mcp, context):
        @mcp.tool(output_schema=None, annotations=MUTATING)
        async def RunParallel(actions: Actions) -> ToolResult:
            """Launch 1-8 permitted local calls concurrently. Omit toolset for a core tool.

            Each action takes tool_name, optional toolset and arguments. Locks still apply.
            No retries or rollback. Inspect individual results before repeating an action.
            """
            return await self.runner.run([TimedAction(**a.model_dump()) for a in actions], 0)

        @mcp.tool(output_schema=None, annotations=MUTATING)
        async def RunSynchronized(actions: TimedActions, lead_ms: Delay = 100) -> ToolResult:
            """Dispatch local tools against one clock with optional offsets and dependencies.

            Use tool_name, arguments and optionally toolset. offset_ms is relative to the
            shared target, or to the last successful return of the earlier zero-based action
            indices in after. Failure skips dependents. Best effort, not a real-time guarantee.
            """
            return await self.runner.run(actions, lead_ms)

        @mcp.tool(output_schema=None, annotations=MUTATING)
        async def ScheduleAction(action: Action, delay_ms: Delay) -> ToolResult:
            """Wait 0-60000 ms after preflight, run one local action and return its timing."""
            return await self.runner.run([TimedAction(**action.model_dump())], delay_ms)

        @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False,
                                              idempotentHint=True, openWorldHint=False))
        async def GetTimingReport(run_id: str) -> dict:
            """Read dispatch timestamps for a recent run in this session, without its arguments or results."""
            return self.runner.report(run_id)

    async def start(self, context):
        pass

    async def stop(self, context):
        self.runner.clear()
