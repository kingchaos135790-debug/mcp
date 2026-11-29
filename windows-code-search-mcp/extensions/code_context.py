from __future__ import annotations

from fastmcp import FastMCP
from mcp.types import ToolAnnotations

from context_collection.collector import ContextCollector
from context_collection.store import compact_json
from server_runtime import ServerContext
from session_context import get_current_chat_session_id, get_current_request_session_id


def _owner() -> str:
    return get_current_chat_session_id() or get_current_request_session_id()


class CodeContextExtension:
    def register(self, mcp: FastMCP, context: ServerContext) -> None:
        collector = ContextCollector(context.engine.run_tool)

        def annotations(name: str) -> ToolAnnotations:
            return ToolAnnotations(title=name, readOnlyHint=True, destructiveHint=False,
                                   idempotentHint=False, openWorldHint=False)

        @mcp.tool(name="collect_code_context", annotations=annotations("collect_code_context"),
                  description="Collect exact live code for a repository query using bounded hybrid search, GitNexus relationships and lexical references. Returns source ranges, warnings, evidence IDs and a cursor. Not exhaustive.")
        def collect_code_context(repo: str, query: str, depth: int = 2, seed_limit: int = 3,
                                 limit: int = 30, include_callers: bool = True,
                                 include_callees: bool = True, include_tests: bool = True,
                                 max_chars: int = 9000) -> str:
            return compact_json(collector.collect(_owner(), repo, query, depth=depth,
                seed_limit=seed_limit, limit=limit, include_callers=include_callers,
                include_callees=include_callees, include_tests=include_tests, max_chars=max_chars))

        @mcp.tool(name="expand_code_context", annotations=annotations("expand_code_context"),
                  description="Page source ranges using nextCursor, or set depth, seed_limit, limit, direction or focus_symbol to collect a fresh expanded snapshot. Use cursor=0 for fresh expansion. Same node and session required.")
        def expand_code_context(context_id: str, cursor: int = 0, max_chars: int = 9000,
                                depth: int | None = None, seed_limit: int | None = None,
                                limit: int | None = None, direction: str | None = None,
                                focus_symbol: str | None = None) -> str:
            return compact_json(collector.expand(_owner(), context_id, cursor, max_chars,
                depth=depth, seed_limit=seed_limit, limit=limit, direction=direction,
                focus_symbol=focus_symbol))

        @mcp.tool(name="get_context_evidence", annotations=annotations("get_context_evidence"),
                  description="Retrieve exact source range, full UTF-8 file snapshot, or original JSON evidence from a context snapshot. Concatenate content using nextOffset; snapshotCurrent indicates whether source is still current.")
        def get_context_evidence(context_id: str, evidence_id: str, offset: int = 0,
                                 max_chars: int = 9000) -> str:
            return compact_json(collector.evidence(_owner(), context_id, evidence_id, offset, max_chars))

    async def start(self, context: ServerContext) -> None:
        pass

    async def stop(self, context: ServerContext) -> None:
        pass
