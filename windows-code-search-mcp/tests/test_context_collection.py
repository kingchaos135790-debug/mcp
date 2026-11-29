from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from context_collection.collector import ContextCollector
from context_collection.ranges import build_source_blocks
from context_collection.store import EvidenceStore, compact_json


def snapshot(path: str, text: str) -> dict:
    return {"filePath": path, "content": text, "fileSha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}


def candidate(file: dict, start: int, end: int, priority: int = 90, reason: str = "test") -> dict:
    return {"filePath": file["filePath"], "fileSha256": file["fileSha256"],
            "startLine": start, "endLine": end, "reason": reason, "priority": priority}


class ContextCollectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.calls = []
        self.first = snapshot("first.py", "a\r\nb\r\nc\r\nd\r\né\r\n")
        self.large = snapshot("large.py", "x" * 3000 + "\n")
        for file in (self.first, self.large):
            (self.root / file["filePath"]).write_bytes(file["content"].encode("utf-8"))

    def engine(self, name, payload):
        self.calls.append((name, payload))
        return {"repoRoot": str(self.root), "repoId": "test-repo", "snapshots": [self.first, self.large],
                "ranges": [candidate(self.first, 1, 3, 100, "definition"),
                           candidate(self.first, 2, 4, 90, "caller"),
                           candidate(self.large, 1, 1, 80)],
                "warnings": ["graph bounded"], "coverage": {"exhaustive": False},
                "pendingSeeds": [{"name": "other"}],
                "evidence": [{"kind": "context", "target": "foo", "result": {"data": "é" * 100}}],
                "unresolved": []}

    def test_merge_exact_source_and_full_file_evidence(self):
        collector = ContextCollector(self.engine)
        result = collector.collect("session", "repo", "foo", max_chars=2000)
        self.assertLessEqual(len(compact_json(result).encode("utf-8")), 2000)
        self.assertEqual(result["sources"][0]["content"], "a\nb\nc\nd")
        self.assertEqual(result["sources"][0]["reasons"], ["caller", "definition"])
        self.assertEqual(result["pendingSeedCount"], 1)
        self.assertTrue(result["sources"][0]["snapshotCurrent"])
        page = collector.expand("session", result["contextId"], result["nextCursor"], 1000) if result["nextCursor"] is not None else result
        deferred = page["sources"][-1]
        self.assertTrue(deferred["contentDeferred"])
        self.assertEqual(deferred["evidenceId"], "source-1")
        key = result["contextId"]
        parts = []
        offset = 0
        while offset is not None:
            evidence = collector.evidence("session", key, "source-1", offset, 1000)
            self.assertLessEqual(len(compact_json(evidence).encode("utf-8")), 1000)
            parts.append(evidence["content"])
            offset = evidence["nextOffset"]
        self.assertEqual("".join(parts), "x" * 3000)
        full = collector.evidence("session", key, result["sources"][0]["fileEvidenceId"], 0, 1000)
        self.assertEqual(full["content"], self.first["content"])
        self.assertEqual(full["encoding"], "utf8-file-text")
        raw = collector.evidence("session", key, "raw-0", 0, 1000)
        self.assertEqual(json.loads(raw["content"])["result"]["data"], "é" * 100)
        offset = 0
        manifest_parts = []
        while offset is not None:
            page = collector.evidence("session", key, "manifest", offset, 1000)
            manifest_parts.append(page["content"])
            offset = page["nextOffset"]
            self.assertLessEqual(len(compact_json(page).encode("utf-8")), 1000)
        manifest = json.loads("".join(manifest_parts))
        self.assertEqual(manifest["warnings"], ["graph bounded"])
        self.assertEqual(manifest["sourceEvidence"][0]["evidenceId"], "source-0")

    def test_drift_preserves_snapshot_and_flags_stale(self):
        (self.root / "first.py").write_text("changed", encoding="utf-8")
        collector = ContextCollector(self.engine)
        result = collector.collect("s", "repo", "foo")
        self.assertFalse(result["sources"][0]["snapshotCurrent"])
        self.assertEqual(result["sources"][0]["content"], "a\nb\nc\nd")
        data = collector.evidence("s", result["contextId"], result["sources"][0]["fileEvidenceId"], 0, 1000)
        self.assertFalse(data["snapshotCurrent"])
        self.assertEqual(data["content"], self.first["content"])

    def test_reject_mismatched_snapshot_and_outside_path(self):
        bad = {**self.first, "fileSha256": "bad"}
        outside = snapshot("../outside.py", "outside")
        blocks, warnings, files = build_source_blocks(self.root,
            [candidate(bad, 1, 1), candidate(outside, 1, 1)], [bad, outside])
        self.assertFalse(blocks)
        self.assertFalse(files)
        self.assertTrue(any("digest mismatch" in warning for warning in warnings))
        self.assertTrue(any("repository-relative" in warning for warning in warnings))

    def test_session_isolation_eviction_and_expansion(self):
        collector = ContextCollector(self.engine, EvidenceStore(max_contexts=1))
        first = collector.collect("owner", "repo", "foo")
        with self.assertRaisesRegex(ValueError, "another session"):
            collector.expand("other", first["contextId"], 0, 1000)
        second = collector.expand("owner", first["contextId"], 0, 1000, depth=3,
                                  direction="upstream", focus_symbol="other")
        self.assertEqual(second["previousContextId"], first["contextId"])
        self.assertEqual(self.calls[-1][1]["depth"], 3)
        self.assertEqual(self.calls[-1][1]["query"], "other")
        self.assertFalse(self.calls[-1][1]["includeCallees"])
        with self.assertRaisesRegex(ValueError, "unavailable"):
            collector.evidence("owner", first["contextId"], "raw-0", 0, 1000)

    def test_storage_limit_fails_explicitly(self):
        collector = ContextCollector(self.engine, EvidenceStore(max_bytes=10))
        with self.assertRaisesRegex(ValueError, "storage limit"):
            collector.collect("s", "repo", "foo")


if __name__ == "__main__":
    unittest.main()
