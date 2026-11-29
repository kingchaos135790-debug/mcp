"""Compact discovery and bounded selective reads of immutable evidence."""
from __future__ import annotations

from .store import ContextSnapshot, _size, _validate_budget, read_evidence


def validate_mode(mode: str) -> None:
    if mode not in {"manifest", "source"}:
        raise ValueError("response_mode must be manifest or source")


def manifest_page(snapshot: ContextSnapshot, context_id: str, cursor: int,
                  max_chars: int, metadata: dict | None = None) -> dict:
    _validate_budget(max_chars)
    if not 0 <= cursor <= len(snapshot.sources):
        raise ValueError("Invalid source cursor")
    result = {"contextId": context_id, **(metadata or {}), "responseMode": "manifest",
              "sources": [], "sourceCount": len(snapshot.sources), "maxChars": max_chars,
              "nextCursor": cursor if cursor < len(snapshot.sources) else None}
    fields = ("evidenceId", "fileEvidenceId", "filePath", "startLine", "endLine", "priority", "reasons")
    for i in range(cursor, len(snapshot.sources)):
        item = {key: snapshot.sources[i][key] for key in fields}
        symbols = snapshot.sources[i].get("symbols", [])
        if symbols:
            item["symbols"] = symbols
        next_cursor = i + 1 if i + 1 < len(snapshot.sources) else None
        trial = {**result, "sources": [*result["sources"], item], "nextCursor": next_cursor}
        if _size(trial) > max_chars and symbols:
            # Preserve as many precise symbol spans as the descriptor budget permits.
            item["symbols"] = []
            item["symbolCount"] = len(symbols)
            item["symbolsDeferred"] = True
            for symbol in symbols:
                item["symbols"].append(symbol)
                if _size({**result, "sources": [*result["sources"], item], "nextCursor": next_cursor}) > max_chars:
                    item["symbols"].pop()
                    break
            trial = {**result, "sources": [*result["sources"], item], "nextCursor": next_cursor}
        if _size(trial) > max_chars:
            if result["sources"] or metadata:
                break
            # A long pathname can exceed a small budget. The manifest and evidence
            # retain the full descriptor, and the cursor still advances.
            item = {key: item[key] for key in ("evidenceId", "fileEvidenceId", "startLine", "endLine")}
            item["metadataDeferred"] = True
            trial = {**result, "sources": [item], "nextCursor": next_cursor}
            if _size(trial) > max_chars:
                raise ValueError("Manifest budget too small for a descriptor")
        result = trial
    if _size(result) > max_chars:
        raise ValueError("Manifest budget too small for metadata")
    return result


def batch_evidence(snapshot: ContextSnapshot, context_id: str,
                   requests: dict[str, int], max_chars: int) -> dict:
    _validate_budget(max_chars)
    if max_chars < 2000:
        raise ValueError("Batch max_chars must be at least 2000; use the single-evidence endpoint for smaller pages")
    if not 1 <= len(requests) <= 8:
        raise ValueError("Request between one and eight evidence IDs")
    lengths = {key: len(value) for key, value in snapshot.evidence.items()}
    lengths.update({key: len(value["content"]) for key, value in snapshot.files.items()})
    lengths.update({value["evidenceId"]: len(value["content"]) for value in snapshot.sources})
    for key, offset in requests.items():
        if key not in lengths:
            raise ValueError(f"Unknown evidence ID: {key}")
        if type(offset) is not int or offset < 0:
            raise ValueError("Evidence offsets must be nonnegative integers")
        if offset > lengths[key]:
            raise ValueError(f"Offset beyond evidence length: {key}")
    result = {"contextId": context_id, "items": [], "nextRequests": dict(requests)}
    for key, offset in requests.items():
        # Reserve the continuation map, plus room for a larger decimal offset.
        available = max_chars - _size(result) - 32
        if available < 1000:
            if not result["items"]:
                # The single-record endpoint supports budgets as small as 1000.
                raise ValueError("Batch budget too small; increase max_chars or use get_context_evidence")
            break
        page = read_evidence(snapshot, context_id, key, offset, available)
        if result["items"] and page["nextOffset"] is not None:
            # Prefer a complete next record on the following batch over splitting
            # it into a tiny tail fragment solely to fill the current response.
            break
        item = {k: v for k, v in page.items() if k != "contextId"}
        pending = dict(result["nextRequests"])
        if page["nextOffset"] is None:
            del pending[key]
        else:
            pending[key] = page["nextOffset"]
        trial = {**result, "items": [*result["items"], item], "nextRequests": pending}
        if _size(trial) > max_chars:
            raise RuntimeError("Batch evidence exceeded response budget")
        result = trial
        if page["nextOffset"] is not None:
            break
    return result
