from __future__ import annotations

from pathlib import Path
from typing import Callable

from .ranges import build_source_blocks
from .store import EvidenceStore, source_page, read_evidence, initial_metadata


class ContextCollector:
    def __init__(self, run_engine: Callable, store: EvidenceStore | None = None):
        self.run_engine = run_engine
        self.store = store if store is not None else EvidenceStore()

    def collect(self, owner: str, repo: str, query: str, *, depth: int = 2,
                seed_limit: int = 3, limit: int = 30, include_callers: bool = True,
                include_callees: bool = True, include_tests: bool = True,
                max_chars: int = 9000, previous_context_id: str | None = None) -> dict:
        if not repo.strip() or not query.strip():
            raise ValueError("repo and query are required")
        if not 1000 <= max_chars <= 100000:
            raise ValueError("max_chars must be between 1000 and 100000")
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
        manifest = {"repoId": result["repoId"], "repoRoot": str(root), "query": query,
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
        key = self.store.put(owner, str(root), manifest, blocks, raw, files)
        stored = self.store.get(key, owner)
        metadata = initial_metadata(stored, max_chars)
        if previous_context_id is not None:
            metadata["previousContextId"] = previous_context_id
        return source_page(stored, key, 0, max_chars, metadata)

    def expand(self, owner: str, context_id: str, cursor: int, max_chars: int, *,
               depth: int | None = None, seed_limit: int | None = None, limit: int | None = None,
               direction: str | None = None, focus_symbol: str | None = None) -> dict:
        snapshot = self.store.get(context_id, owner)
        if all(x is None for x in (depth, seed_limit, limit, direction, focus_symbol)):
            return source_page(snapshot, context_id, cursor, max_chars)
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
                              max_chars=max_chars, previous_context_id=context_id, **options)

    def evidence(self, owner: str, context_id: str, evidence_id: str, offset: int, max_chars: int) -> dict:
        return read_evidence(self.store.get(context_id, owner), context_id, evidence_id, offset, max_chars)
