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
                  description="Collect exact live code for a repository query using bounded hybrid search, GitNexus relationships and lexical references. Defaults to compact manifest of source locations, warnings and evidence IDs. response_mode=source includes code. Not exhaustive.")
        def collect_code_context(repo: str, query: str, depth: int = 2, seed_limit: int = 3,
                                 limit: int = 30, include_callers: bool = True,
                                 include_callees: bool = True, include_tests: bool = True,
                                 max_chars: int = 5000, response_mode: str = "manifest", portable: bool = False) -> str:
            return compact_json(collector.collect(_owner(), repo, query, depth=depth,
                seed_limit=seed_limit, limit=limit, include_callers=include_callers,
                include_callees=include_callees, include_tests=include_tests, max_chars=max_chars,
                response_mode=response_mode, portable=portable))

        @mcp.tool(name="expand_code_context", annotations=annotations("expand_code_context"),
                  description="Page manifest or source using nextCursor; set response_mode to switch view. Set depth, seed_limit, limit, direction or focus_symbol for a fresh snapshot (cursor=0). Same node/session or explicit portable continuation key.")
        def expand_code_context(context_id: str, cursor: int = 0, max_chars: int = 5000,
                                depth: int | None = None, seed_limit: int | None = None,
                                limit: int | None = None, direction: str | None = None,
                                focus_symbol: str | None = None, response_mode: str | None = None,
                                continuation_key: str = "") -> str:
            return compact_json(collector.expand(_owner(), context_id, cursor, max_chars,
                depth=depth, seed_limit=seed_limit, limit=limit, direction=direction,
                focus_symbol=focus_symbol, response_mode=response_mode, continuation_key=continuation_key))

        @mcp.tool(name="get_context_evidence", annotations=annotations("get_context_evidence"),
                  description="Retrieve exact source range, full UTF-8 file snapshot, or original JSON evidence from a context snapshot. Concatenate content using nextOffset; snapshotCurrent indicates whether source is still current.")
        def get_context_evidence(context_id: str, evidence_id: str, offset: int = 0,
                                 max_chars: int = 5000, continuation_key: str = "") -> str:
            return compact_json(collector.evidence(_owner(), context_id, evidence_id, offset, max_chars, continuation_key))

        @mcp.tool(name="get_context_evidence_batch", annotations=annotations("get_context_evidence_batch"),
                  description="Retrieve up to eight selected exact evidence records in one bounded response. requests maps evidence IDs to Unicode offsets (0 initially); pass nextRequests to continue unfinished records. No silent truncation.")
        def get_context_evidence_batch(context_id: str, requests: dict[str, int],
                                       max_chars: int = 5000, continuation_key: str = "") -> str:
            return compact_json(collector.evidence_batch(_owner(), context_id, requests, max_chars, continuation_key))

    async def start(self, context: ServerContext) -> None:
        pass

    async def stop(self, context: ServerContext) -> None:
        pass
