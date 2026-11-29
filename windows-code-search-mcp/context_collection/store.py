from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import hashlib
import hmac
import json
from pathlib import Path
from threading import RLock
import time
import uuid


def compact_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _size(value: object) -> int:
    # Conservative: UTF-8 byte count also bounds serialized character count.
    return len(compact_json(value).encode("utf-8"))


def _validate_budget(max_chars: int) -> None:
    if not 1000 <= max_chars <= 100000:
        raise ValueError("max_chars must be between 1000 and 100000")


@dataclass(frozen=True)
class ContextSnapshot:
    owner: str
    root: str
    manifest: dict
    sources: tuple[dict, ...]
    evidence: dict[str, str]
    files: dict[str, dict]
    size: int
    created: float
    continuation_digest: str = ""


class EvidenceStore:
    """Node-local bounded snapshots; opaque IDs, session binding when available."""

    def __init__(self, *, ttl_seconds: int = 1800, max_bytes: int = 128 * 1024 * 1024,
                 max_contexts: int = 32):
        self.ttl = ttl_seconds
        self.max_bytes = max_bytes
        self.max_contexts = max_contexts
        self._items: OrderedDict[str, ContextSnapshot] = OrderedDict()
        self._lock = RLock()

    def _prune(self) -> None:
        now = time.monotonic()
        for key in list(self._items):
            if now - self._items[key].created >= self.ttl:
                del self._items[key]

    def put(self, owner: str, root: str, manifest: dict, sources: list[dict],
            raw: list[dict], files: list[dict], continuation_key: str = "") -> str:
        records = {f"raw-{i}": compact_json(item) for i, item in enumerate(raw)}
        file_records = {f"file-{i}": file for i, file in enumerate(files)}
        file_ids = {item["filePath"]: key for key, item in file_records.items()}
        indexed = []
        for i, block in enumerate(sources):
            item = {**block, "evidenceId": f"source-{i}", "fileEvidenceId": file_ids[block["filePath"]]}
            indexed.append(item)
        manifest = {**manifest, "sourceEvidence": [
            {key: value for key, value in item.items() if key != "content"} for item in indexed
        ]}
        records["manifest"] = compact_json(manifest)
        size = sum(len(x.encode("utf-8")) for x in records.values())
        size += _size(indexed) + _size(manifest) + _size(file_records)
        if size > self.max_bytes:
            raise ValueError("Context exceeds evidence storage limit; reduce retrieval bounds")
        digest = hashlib.sha256(continuation_key.encode()).hexdigest() if continuation_key else ""
        snapshot = ContextSnapshot(owner, root, manifest, tuple(indexed), records, file_records, size, time.monotonic(), digest)
        with self._lock:
            self._prune()
            while self._items and (len(self._items) >= self.max_contexts or
                                    sum(x.size for x in self._items.values()) + size > self.max_bytes):
                self._items.popitem(last=False)
            key = uuid.uuid4().hex
            self._items[key] = snapshot
        return key

    def get(self, key: str, owner: str, continuation_key: str = "") -> ContextSnapshot:
        with self._lock:
            self._prune()
            item = self._items.get(key)
            portable = bool(item and item.continuation_digest and continuation_key and
                            hmac.compare_digest(item.continuation_digest, hashlib.sha256(continuation_key.encode()).hexdigest()))
            if item is None or (item.owner != owner and not portable):
                raise ValueError("Context unavailable, expired, or belongs to another session; recollect")
            return item


def freshness(root: str, source: dict) -> bool:
    try:
        base = Path(root).resolve()
        file = (base / source["filePath"]).resolve()
        if not file.is_relative_to(base):
            return False
        with file.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest() == source["fileSha256"]
    except (OSError, ValueError):
        return False


def initial_metadata(snapshot: ContextSnapshot, max_chars: int) -> dict:
    """Always preserve the full manifest; include only metadata that fits the first page."""
    m = snapshot.manifest
    base = {"manifestEvidenceId": "manifest", "coverage": {"exhaustive": False},
            "warningCount": len(m["warnings"]), "unresolvedCount": m["unresolvedCount"],
            "pendingSeedCount": m["pendingSeedCount"], "pendingReferenceFileCount": m["pendingReferenceFileCount"],
            "rawEvidenceCount": len(m["rawEvidence"]), "fileEvidenceCount": len(m["fileEvidence"])}
    budget = max(400, min(max_chars // 3, 3500))
    for key in ("repoId", "query", "responseMode", "collectionOptions", "seeds"):
        trial = {**base, key: m[key]}
        if _size(trial) <= budget:
            base = trial
    previews = []
    for warning in m["warnings"]:
        preview = warning if len(warning) <= 200 else warning[:197] + "..."
        if _size({**base, "warnings": [*previews, preview]}) > budget:
            break
        previews.append(preview)
    base["warnings"] = previews
    for key in ("rawEvidence", "fileEvidence", "repoRoot", "coverage"):
        trial = {**base, key: m[key]}
        if _size(trial) <= budget:
            base = trial
    base["metadataDeferred"] = any(key not in base or base[key] != value for key, value in m.items())
    return base


def source_page(snapshot: ContextSnapshot, context_id: str, cursor: int, max_chars: int,
                metadata: dict | None = None) -> dict:
    _validate_budget(max_chars)
    if not 0 <= cursor <= len(snapshot.sources):
        raise ValueError("Invalid source cursor")
    result = {"contextId": context_id, **(metadata or {}), "responseMode": "source", "sources": [],
              "nextCursor": cursor if cursor < len(snapshot.sources) else None,
              "sourceCount": len(snapshot.sources), "maxChars": max_chars}
    checked: dict[str, bool] = {}
    for index in range(cursor, len(snapshot.sources)):
        source = snapshot.sources[index]
        path = source["filePath"]
        if path not in checked:
            checked[path] = freshness(snapshot.root, source)
        item = {**source, "snapshotCurrent": checked[path]}
        next_cursor = index + 1 if index + 1 < len(snapshot.sources) else None
        trial = {**result, "sources": [*result["sources"], item], "nextCursor": next_cursor}
        if _size(trial) > max_chars:
            # If the full range fits on an empty continuation page, do not defer it
            # merely because this page is already populated.
            empty_page = {"contextId": context_id, "responseMode": "source", "sources": [item], "nextCursor": next_cursor,
                          "sourceCount": len(snapshot.sources), "maxChars": max_chars}
            if _size(empty_page) <= max_chars:
                break
            item = {k: v for k, v in item.items() if k != "content"}
            item["contentDeferred"] = True
            trial = {**result, "sources": [*result["sources"], item], "nextCursor": next_cursor}
            if _size(trial) > max_chars:
                if result["sources"] or metadata:
                    break
                item = {"evidenceId": source["evidenceId"], "fileEvidenceId": source["fileEvidenceId"],
                        "contentDeferred": True, "snapshotCurrent": checked[path]}
                trial = {**result, "sources": [item], "nextCursor": next_cursor}
        result = trial
    return result


def read_evidence(snapshot: ContextSnapshot, context_id: str, evidence_id: str, offset: int, max_chars: int) -> dict:
    _validate_budget(max_chars)
    if offset < 0:
        raise ValueError("Invalid evidence offset")
    extra = {}
    if evidence_id.startswith("source-"):
        source = next((x for x in snapshot.sources if x["evidenceId"] == evidence_id), None)
        if source is None:
            raise ValueError("Unknown evidence ID")
        data = source["content"]
        extra = {k: v for k, v in source.items() if k != "content"}
        extra["snapshotCurrent"] = freshness(snapshot.root, source)
        encoding = "source-text"
    elif evidence_id.startswith("file-"):
        file = snapshot.files.get(evidence_id)
        if file is None:
            raise ValueError("Unknown evidence ID")
        data = file["content"]
        extra = {k: v for k, v in file.items() if k != "content"}
        extra["snapshotCurrent"] = freshness(snapshot.root, file)
        encoding = "utf8-file-text"
    else:
        if evidence_id not in snapshot.evidence:
            raise ValueError("Unknown evidence ID")
        data = snapshot.evidence[evidence_id]
        encoding = "json-text"
    if offset > len(data):
        raise ValueError("Offset beyond evidence length")
    base = {"contextId": context_id, **extra, "evidenceId": evidence_id, "encoding": encoding,
            "offset": offset, "totalChars": len(data)}
    if _size({**base, "content": "", "nextOffset": offset}) > max_chars - 64:
        base = {"contextId": context_id, "evidenceId": evidence_id, "encoding": encoding,
                "offset": offset, "totalChars": len(data), "metadataDeferred": True,
                "snapshotCurrent": extra.get("snapshotCurrent")}
    def page(end: int) -> dict:
        return {**base, "content": data[offset:end], "nextOffset": end if end < len(data) else None}

    low, high = offset, min(len(data), offset + max_chars)
    while low < high:
        mid = (low + high + 1) // 2
        if _size(page(mid)) <= max_chars:
            low = mid
        else:
            high = mid - 1
    if low == offset and offset < len(data):
        raise ValueError("Evidence budget is too small for a page")
    return page(low)
