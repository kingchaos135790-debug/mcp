import unittest

from utils.search_selection import batch_search, select_search_hits, validate_search_options


class SearchSelectionTests(unittest.TestCase):
    def test_unique_hits_preserve_exact_priority_and_raw_fallback(self):
        first = {"repoId": "r", "filePath": "./src/a.py", "line": 5, "text": "x" * 900}
        duplicate = {"repoId": "r", "file": r"SRC\a.py", "startLine": 5, "endLine": 5}
        other = {"repoId": "r2", "file": "src/a.py", "line": 5}
        fallback = {"repoId": "r", "path": "src/b.py", "line": 12}
        data = {"exact_matches": [first], "fused": [duplicate, other], "lexical": [fallback]}
        exact, ranked = select_search_hits(data, 3, "compact")
        self.assertEqual(len(exact), 1)
        self.assertEqual([hit["repoId"] for hit in ranked], ["r2", "r"])
        self.assertEqual(ranked[-1]["filePath"], "src/b.py")
        self.assertEqual(len(exact[0]["snippet"]), 240)
        self.assertTrue(exact[0]["snippetTruncated"])
        context, _ = select_search_hits(data, 3, "context")
        self.assertEqual(len(context[0]["snippet"]), 800)

    def test_same_file_unknown_ranges_keep_distinct_symbols(self):
        hits = [{"filePath": "a.py", "symbol": symbol} for symbol in ("one", "two")]
        _, ranked = select_search_hits({"fused": hits}, 2, "compact")
        self.assertEqual(len(ranked), 2)

    def test_context_preserves_graph_metadata(self):
        hit = {"filePath": "a.py", "symbolId": "s1", "module": "core", "processes": [{"id": "p1", "label": "flow"}]}
        _, compact = select_search_hits({"fused": [hit]}, 1, "compact")
        _, context = select_search_hits({"fused": [hit]}, 1, "context")
        self.assertEqual(compact[0]["symbolId"], "s1")
        self.assertEqual(context[0]["processes"], hit["processes"])
        self.assertNotIn("processes", compact[0])

    def test_batch_merges_and_reports_partial_errors(self):
        calls = []
        shared = {"repoId": "r", "filePath": "shared.py", "line": 1}

        def search(query):
            calls.append(query)
            if query == "bad":
                raise RuntimeError("offline")
            return {"fused": [{"filePath": query + ".py", "line": 2}, shared],
                    "status": {"warnings": ["stale"]} if query == "a" else {}}

        result = batch_search(search, ["a", " a ", "b", "bad"], 3, "compact")
        self.assertEqual(calls, ["a", "b", "bad"])
        self.assertEqual(result["results"][0]["filePath"], "shared.py")
        self.assertEqual(result["results"][0]["queryIndices"], [0, 1])
        self.assertEqual(result["candidateCount"], 3)
        self.assertTrue(result["partial"])
        self.assertEqual(result["errors"], {"2": "offline"})
        self.assertEqual(result["warnings"], {"0": ["stale"]})

    def test_bounds_and_invalid_modes(self):
        for limit in (0, 51, True):
            with self.assertRaises(ValueError):
                validate_search_options(limit, "compact")
        for queries in ([], [" "], ["a"] * 9):
            with self.assertRaises(ValueError):
                batch_search(lambda _: {}, queries, 8, "compact")
        with self.assertRaises(ValueError):
            batch_search(lambda _: {}, ["a"], 8, "debug")
