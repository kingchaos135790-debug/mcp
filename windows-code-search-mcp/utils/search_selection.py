from __future__ import annotations

from collections.abc import Callable
from pathlib import PureWindowsPath

from utils.search_normalization import coerce_line_number

SEARCH_MODES = {"compact", "context", "debug"}
MAX_BATCH_QUERIES = 8
MAX_RESULTS = 50


def validate_search_options(limit: int, response_mode: str) -> None:
    if type(limit) is not int or not 1 <= limit <= MAX_RESULTS:
        raise ValueError("limit must be between 1 and 50")
    if response_mode not in SEARCH_MODES:
        raise ValueError("response_mode must be compact, context, or debug")


def hit_identity(hit: dict) -> tuple:
    path = str(hit.get("filePath") or hit.get("file") or hit.get("path") or "")
    repo = str(hit.get("repoId") or hit.get("repoName") or "").casefold()
    start = coerce_line_number(hit.get("startLine")) or coerce_line_number(hit.get("line"))
    end = coerce_line_number(hit.get("endLine")) or start
    # Unknown ranges must retain distinct symbols rather than collapsing a file.
    symbol = str(hit.get("symbol") or "") if start is None else ""
    return repo, str(PureWindowsPath(path)).casefold(), start, end, symbol


def compact_hit(hit: dict, response_mode: str) -> dict:
    keys = (
        "repoId", "repoName", "symbol", "kind", "type", "startLine", "endLine",
        "line", "score", "resultSource", "source", "sources", "matchKind",
        "backend", "gitnexusRank", "lexicalRank", "repoRoot", "symbolId", "module",
    )
    item = {key: hit[key] for key in keys if hit.get(key) is not None}
    item["filePath"] = hit.get("filePath") or hit.get("file") or hit.get("path")
    snippet = hit.get("snippet") or hit.get("text") or hit.get("content")
    if isinstance(snippet, str) and snippet:
        budget = 240 if response_mode == "compact" else 800
        item["snippet"] = snippet[:budget]
        if len(snippet) > budget:
            item["snippetTruncated"] = True
    processes = hit.get("processes")
    if response_mode == "context" and isinstance(processes, list) and processes:
        item["processes"] = processes
    return item


def select_search_hits(result: dict, limit: int, response_mode: str) -> tuple[list, list]:
    """Preserve exact-match priority, then ranked results, then raw fallbacks."""
    exact, ranked = [], []
    seen = set()
    for section in ("exact_matches", "fused", "lexical", "gitnexus"):
        for hit in result.get(section) or []:
            if not isinstance(hit, dict) or not (hit.get("filePath") or hit.get("file") or hit.get("path")):
                continue
            identity = hit_identity(hit)
            if identity in seen:
                continue
            seen.add(identity)
            target = exact if section == "exact_matches" else ranked
            target.append(compact_hit(hit, response_mode))
            if len(exact) + len(ranked) >= limit:
                return exact, ranked
    return exact, ranked


def batch_search(
    search: Callable[[str], object], queries: list[str], limit: int, response_mode: str,
) -> dict:
    validate_search_options(limit, response_mode)
    if response_mode == "debug":
        raise ValueError("batch search supports compact or context response_mode")
    if not isinstance(queries, list) or not 1 <= len(queries) <= MAX_BATCH_QUERIES:
        raise ValueError("queries must contain 1 to 8 strings")
    if any(not isinstance(query, str) or not query.strip() for query in queries):
        raise ValueError("queries must be nonempty strings")
    queries = list(dict.fromkeys(query.strip() for query in queries))
    candidates: dict[tuple, dict] = {}
    errors, warnings = {}, {}
    for index, query in enumerate(queries):
        try:
            result = search(query)
            if not isinstance(result, dict) or result.get("error") or not any(
                isinstance(result.get(section), list)
                for section in ("exact_matches", "fused", "lexical", "gitnexus")
            ):
                raise ValueError("Invalid search response")
            exact, ranked = select_search_hits(result, limit, response_mode)
            status = result.get("status") or {}
            if isinstance(status, dict) and status.get("warnings"):
                warnings[str(index)] = status["warnings"]
            for rank, hit in enumerate(exact + ranked, 1):
                key = hit_identity(hit)
                entry = candidates.setdefault(key, {"hit": hit, "score": 0.0, "queries": []})
                entry["score"] += 1 / (60 + rank)
                entry["queries"].append(index)
        except Exception as exc:
            errors[str(index)] = (str(exc) or type(exc).__name__)[:500]
    ordered = sorted(candidates.values(), key=lambda entry: -entry["score"])
    return {
        "queries": queries,
        "results": [
            {**entry["hit"], "queryIndices": entry["queries"], "batchScore": round(entry["score"], 8)}
            for entry in ordered[:limit]
        ],
        "candidateCount": len(candidates),
        "partial": bool(errors),
        "errors": errors,
        "warnings": warnings,
    }
