from __future__ import annotations

from pathlib import Path
import secrets
from typing import Callable

from .ranges import build_source_blocks
from .store import EvidenceStore, source_page, read_evidence, initial_metadata
from .selection import manifest_page, batch_evidence, validate_mode


class ContextCollector:
    def __init__(self, run_engine: Callable, store: EvidenceStore | None = None):
        self.run_engine = run_engine
        self.store = store if store is not None else EvidenceStore()

    def collect(self, owner: str, repo: str, query: str, *, depth: int = 2,
                seed_limit: int = 3, limit: int = 30, include_callers: bool = True,
                include_callees: bool = True, include_tests: bool = True,
                max_chars: int = 5000, previous_context_id: str | None = None,
                response_mode: str = "manifest", portable: bool = False) -> dict:
        if not repo.strip() or not query.strip():
            raise ValueError("repo and query are required")
        if not 1000 <= max_chars <= 100000:
            raise ValueError("max_chars must be between 1000 and 100000")
        validate_mode(response_mode)
        result = self.run_engine("collect_code_candidates", {
            "repo": repo, "query": query, "depth": depth, "seedLimit": seed_limit,
            "limit": limit, "includeCallers": include_callers, "includeCallees": include_callees,
            "includeTests": include_tests,
        })
        if not isinstance(result, dict) or not isinstance(result.get("ranges"), list):
            raise RuntimeError("Invalid context collection response")
        root = Path(result["repoRoot"]).resolve()
        blocks, warnings, files = build_source_blocks(root, result["ranges"], result["snapshots"])
        raw = list(result.get("evidence", []))
        raw.append({"kind": "candidate-manifest", "result": {
            key: val for key, val in result.items() if key not in {"evidence", "snapshots"}}})
        manifest = {"repoId": result["repoId"], "repoRoot": str(root), "query": query, "responseMode": response_mode,
                    "coverage": result.get("coverage", {"exhaustive": False}),
                    "seeds": result.get("seeds", []), "warnings": list(dict.fromkeys(
                        [*result.get("warnings", []), *warnings])),
                    "unresolvedCount": len(result.get("unresolved", [])),
                    "pendingSeedCount": len(result.get("pendingSeeds", [])),
                    "pendingReferenceFileCount": sum(len(x["paths"]) for x in result.get("pendingReferenceFiles", [])),
                    "collectionOptions": {"depth": depth, "seed_limit": seed_limit, "limit": limit,
                                          "include_callers": include_callers, "include_callees": include_callees,
                                          "include_tests": include_tests},
                    "fileEvidence": [{"evidenceId": f"file-{i}", "filePath": file["filePath"],
                                      "fileSha256": file["fileSha256"]} for i, file in enumerate(files)],
                    "rawEvidence": [{"evidenceId": f"raw-{i}", "kind": item.get("kind"),
                                     "target": item.get("target")} for i, item in enumerate(raw)]}
        continuation_key = secrets.token_urlsafe(32) if portable else ""
        key = self.store.put(owner, str(root), manifest, blocks, raw, files, continuation_key)
        stored = self.store.get(key, owner)
        metadata = initial_metadata(stored, max_chars)
        if previous_context_id is not None:
            metadata["previousContextId"] = previous_context_id
        if continuation_key:
            metadata["continuationKey"] = continuation_key
        page = manifest_page if response_mode == "manifest" else source_page
        return page(stored, key, 0, max_chars, metadata)

    def expand(self, owner: str, context_id: str, cursor: int, max_chars: int, *,
               depth: int | None = None, seed_limit: int | None = None, limit: int | None = None,
               direction: str | None = None, focus_symbol: str | None = None,
               response_mode: str | None = None, continuation_key: str = "") -> dict:
        snapshot = self.store.get(context_id, owner, continuation_key)
        mode = snapshot.manifest.get("responseMode", "source") if response_mode is None else response_mode
        validate_mode(mode)
        if all(x is None for x in (depth, seed_limit, limit, direction, focus_symbol)):
            page = manifest_page if mode == "manifest" else source_page
            return page(snapshot, context_id, cursor, max_chars)
        if cursor != 0:
            raise ValueError("A fresh expansion must start at cursor=0")
        options = dict(snapshot.manifest["collectionOptions"])
        for key, value in (("depth", depth), ("seed_limit", seed_limit), ("limit", limit)):
            if value is not None:
                options[key] = value
        if direction is not None:
            if direction not in {"upstream", "downstream", "both"}:
                raise ValueError("direction must be upstream, downstream, or both")
            options.update(include_callers=direction != "downstream", include_callees=direction != "upstream")
        return self.collect(owner, snapshot.manifest["repoId"],
                              focus_symbol if focus_symbol is not None else snapshot.manifest["query"],
                              max_chars=max_chars, previous_context_id=context_id, response_mode=mode,
                              portable=bool(snapshot.continuation_digest), **options)

    def evidence(self, owner: str, context_id: str, evidence_id: str, offset: int, max_chars: int,
                 continuation_key: str = "") -> dict:
        return read_evidence(self.store.get(context_id, owner, continuation_key), context_id, evidence_id, offset, max_chars)

    def evidence_batch(self, owner: str, context_id: str, requests: dict[str, int],
                       max_chars: int, continuation_key: str = "") -> dict:
        return batch_evidence(self.store.get(context_id, owner, continuation_key), context_id, requests, max_chars)
