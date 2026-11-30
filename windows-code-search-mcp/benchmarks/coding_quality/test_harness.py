from __future__ import annotations

from decimal import Decimal
import json
from pathlib import Path
import tempfile
import unittest

from cases import BY_ID, TASKS
from telemetry import compare, read_usage
from workspace import outside_repo, patch_stats, regular_tree, REPO, tree_digest


class HarnessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def usage(self, complete=True):
        return {"complete": complete, "model_config": "fixture-model-settings",
                "tool_calls": 3, "wall_seconds": 2.5, "requests": [
                    {"request_id": "p1", "model": "premium-fixture", "tier": "premium",
                     "input_tokens": 1000, "output_tokens": 100, "cached_input_tokens": 200,
                     "input_usd_per_million": "2", "output_usd_per_million": "8",
                     "cached_input_usd_per_million": "0.5"},
                    {"request_id": "l1", "model": "local-fixture", "tier": "local",
                     "input_tokens": 3000, "output_tokens": 500}]}

    def load(self, data):
        path = self.root / "usage.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return read_usage(path)

    def test_absent_and_incomplete_usage_not_zero(self):
        for row in (read_usage(None), self.load(self.usage(False))):
            self.assertFalse(row["usageComplete"])
            self.assertIsNone(row["premiumTotalTokens"])
            self.assertIsNone(row["premiumCostUsd"])

    def test_exact_cost_cached_and_local_tokens(self):
        row = self.load(self.usage())
        self.assertTrue(row["usageComplete"])
        self.assertEqual(row["premiumTotalTokens"], 1100)
        self.assertEqual(row["localTotalTokens"], 3500)
        self.assertEqual(Decimal(row["premiumCostUsd"]), Decimal("0.0025"))
        self.assertEqual(row["modelRequests"], 2)
        self.assertEqual(row["toolCalls"], 3)

    def test_missing_rate_preserves_tokens_but_not_price(self):
        data = self.usage()
        del data["requests"][0]["cached_input_usd_per_million"]
        row = self.load(data)
        self.assertEqual(row["premiumInputTokens"], 1000)
        self.assertIsNone(row["premiumCostUsd"])

    def test_invalid_usage_rejected(self):
        for field, value in (("input_tokens", True), ("output_tokens", -1), ("cached_input_tokens", 1001),
                             ("input_usd_per_million", "-1"), ("output_usd_per_million", "NaN")):
            data = self.usage()
            data["requests"][0][field] = value
            with self.assertRaises(ValueError):
                self.load(data)
        data = self.usage()
        data["requests"].append(data["requests"][0])
        with self.assertRaisesRegex(ValueError, "unique"):
            self.load(data)

    def test_paired_quality_and_missing_telemetry(self):
        def row(task, solved, tokens, version="v1"):
            return {"taskId": task, "solved": solved, "premiumTotalTokens": tokens,
                    "baseCommit": "abc", "harnessDigest": version}
        left = [row("a", True, 100), row("b", True, 200), row("c", True, 300), row("left-only", True, 5)]
        right = [row("a", True, 80), row("b", False, 50), row("c", True, None)]
        result = compare(left, right)
        self.assertEqual(result["pairedTasks"], 3)
        self.assertEqual(result["regressions"], ["b"])
        self.assertEqual(result["leftOnly"], ["left-only"])
        metric = result["metrics"]["premiumTotalTokens"]
        self.assertEqual(metric["allMeasuredPairs"]["tasks"], 2)
        self.assertEqual(metric["bothSolved"]["tasks"], 1)
        self.assertEqual(Decimal(metric["bothSolved"]["reductionPercent"]), 20)
        with self.assertRaises(ValueError):
            compare(left, [row("a", True, 80, "v2")])

    def test_scope_hash_and_file_length(self):
        task = BY_ID["search-limit-type"]
        source = task.allowed[0]
        before = {source: b"original\n", "tests/test_one.py": b"test\n"}
        good = {**before, source: b"fixed\n"}
        self.assertTrue(patch_stats(before, good, task)["scopePassed"])
        self.assertNotEqual(tree_digest(before), tree_digest(good))
        for bad in ({**good, "tests/test_one.py": b"changed"}, {source: b"fixed"},
                    {**good, source: b"x\n" * 701}, {**good, "extra.py": b"new"}):
            self.assertFalse(patch_stats(before, bad, task)["scopePassed"])

    def test_tree_skips_only_expected_cache_artifacts(self):
        (self.root / "test.py").write_text("x", encoding="utf-8")
        (self.root / "__pycache__").mkdir()
        (self.root / "__pycache__" / "test.pyc").write_bytes(b"cache")
        self.assertEqual(regular_tree(self.root), {"test.py": b"x"})
        self.assertEqual(len(TASKS), 20)
        with self.assertRaises(ValueError):
            outside_repo(REPO / "benchmark-output")


if __name__ == "__main__":
    unittest.main()
