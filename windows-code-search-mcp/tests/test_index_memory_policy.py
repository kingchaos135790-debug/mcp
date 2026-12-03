from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import asyncio
import json
import tempfile
import unittest

from runtime.index_memory_policy import IndexDeferred, check_admission, load_policy
from runtime.repository_auto_indexer import RepositoryAutoIndexer


class IndexMemoryPolicyTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.config = SimpleNamespace(managed_repositories_path=str(self.root / "repos.json"))
        self.policy = self.root / "index-memory-policy.json"
        self.calls = []

    def write(self, **values):
        self.policy.write_text(json.dumps(values), encoding="utf-8")

    def test_missing_policy_preserves_existing_behavior(self):
        with patch("runtime.index_memory_policy.memory_headroom", side_effect=AssertionError):
            self.assertEqual(check_admission(self.config, "watch"), {})

    def test_thresholds_and_exact_boundary(self):
        self.write(minimum_available_mib=4096, minimum_commit_headroom_mib=4096)
        for available, commit in ((4095, 9000), (9000, 4095), (1900, 9000)):
            with patch("runtime.index_memory_policy.memory_headroom", return_value=(available, commit)):
                with self.assertRaisesRegex(IndexDeferred, "Existing index retained"):
                    check_admission(self.config, "manual")
        with patch("runtime.index_memory_policy.memory_headroom", return_value=(4096, 4096)):
            self.assertEqual(check_admission(self.config, "watch"), {"availableMiB": 4096, "commitHeadroomMiB": 4096})

    def test_pause_only_blocks_automatic(self):
        self.write(pause_automatic=True)
        for reason in ("startup", "watch"):
            with self.assertRaisesRegex(IndexDeferred, "paused"):
                check_admission(self.config, reason)
        self.assertEqual(check_admission(self.config, "add"), {})

    def test_invalid_policy_fails_closed(self):
        for data in ("{", "[]", '{"pause_automatic":"false"}', '{"minimum_available_mib":true}', '{"unknown":1}'):
            self.policy.write_text(data, encoding="utf-8")
            with self.assertRaises(IndexDeferred):
                load_policy(self.config)

    def test_paused_watch_and_startup_do_not_read_repositories(self):
        self.write(pause_automatic=True)
        indexer = RepositoryAutoIndexer(self.config, SimpleNamespace())
        async def scenario():
            with patch.object(indexer, "load_repositories", side_effect=AssertionError("must not load")):
                await indexer.restart_watcher()
                await indexer.run_startup_indexing()
            self.assertIsNone(indexer._watch_task)
        asyncio.run(scenario())

    def test_deferred_index_does_not_call_engine_or_modify_status(self):
        self.write(minimum_available_mib=4096, minimum_commit_headroom_mib=4096)
        indexer = RepositoryAutoIndexer(self.config, SimpleNamespace(run_tool=lambda *args: self.calls.append(args)))
        with patch("runtime.index_memory_policy.memory_headroom", return_value=(1600, 1800)), \
             patch("runtime.repository_auto_indexer.index_event") as event:
            with self.assertRaises(IndexDeferred):
                asyncio.run(indexer.run_index(str(self.root), "watch"))
            self.assertEqual(event.call_args.args[3], "deferred")
        self.assertFalse(self.calls)
        self.assertFalse(Path(self.config.managed_repositories_path).exists())

    def test_success_records_start_and_finish(self):
        self.write(minimum_available_mib=4096)
        def run(*args):
            self.calls.append(args)
            return {"indexedAt": "test"}
        indexer = RepositoryAutoIndexer(self.config, SimpleNamespace(run_tool=run))
        with patch("runtime.index_memory_policy.memory_headroom", return_value=(5000, 5000)), \
             patch("runtime.repository_auto_indexer.index_event") as event:
            result = asyncio.run(indexer.run_index(str(self.root), "manual", record_result=False))
        self.assertEqual(result, {"indexedAt": "test"})
        self.assertEqual([c.args[3] for c in event.call_args_list], ["started", "finished"])
        self.assertEqual(len(self.calls), 1)


if __name__ == "__main__":
    unittest.main()
