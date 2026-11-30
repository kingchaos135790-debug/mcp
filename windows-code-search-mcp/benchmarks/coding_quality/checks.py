"""Held-out acceptance checks. Execute only trusted local candidate code."""
from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

# Load evaluator definitions before adding the candidate's import path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from cases import BY_ID

ROOT = Path(sys.argv[1]).resolve()
TASK = BY_ID[sys.argv[2]]
sys.path.insert(0, str(ROOT))


def fails(fn, *args):
    with unittest.TestCase().assertRaises(ValueError):
        fn(*args)


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def fixture(root):
    from context_collection.collector import ContextCollector
    text = "alpha\r\nbeta\r\ngamma\r\n" + "é漢🙂" * 1200
    (root / "fixture.py").write_bytes(text.encode())
    file = {"filePath": "fixture.py", "content": text, "fileSha256": sha(text)}
    ranges = [
        dict(filePath="fixture.py", fileSha256=sha(text), startLine=1, endLine=2,
             priority=70, reason="caller", symbol="alpha", symbolKind="function"),
        dict(filePath="fixture.py", fileSha256=sha(text), startLine=2, endLine=3,
             priority=100, reason="definition", symbol="beta", symbolKind="function"),
    ]
    def engine(*_):
        return {"repoRoot": str(root), "repoId": "fixture", "snapshots": [file], "ranges": ranges,
                "warnings": [], "coverage": {"exhaustive": False}, "seeds": [],
                "evidence": [{"kind": "test", "result": "é漢🙂" * 800}]}
    return ContextCollector(engine), file, ranges


def search_limit_type():
    from utils.search_selection import validate_search_options
    for value in (True, False, 0, 51, 1.0, "1"):
        fails(validate_search_options, value, "compact")
    for n in (1, 8, 50):
        for mode in ("compact", "context", "debug"):
            validate_search_options(n, mode)


def search_repository_identity():
    from utils.search_selection import select_search_hits
    hits = [dict(repoId="a", filePath="src/a.py", line=3),
            dict(repoId="b", filePath="src/a.py", line=3),
            dict(repoId="A", filePath=r"SRC\A.py", line=3)]
    _, out = select_search_hits({"fused": hits}, 8, "compact")
    assert [x["repoId"] for x in out] == ["a", "b"]


def search_unknown_symbol():
    from utils.search_selection import select_search_hits
    hits = [{"filePath": "a.py", "symbol": s} for s in ("one", "two", "one")]
    hits += [{"filePath": "a.py", "symbol": s, "line": 4} for s in ("three", "four")]
    _, out = select_search_hits({"fused": hits}, 8, "compact")
    assert [x["symbol"] for x in out] == ["one", "two", "three"]


def batch_query_normalization():
    from utils.search_selection import batch_search
    calls = []
    def search(q):
        calls.append(q)
        return {"fused": [{"filePath": "shared.py", "line": 1}]}
    out = batch_search(search, [" b ", "a", "b", " a"], 5, "compact")
    assert calls == out["queries"] == ["b", "a"]
    assert out["results"][0]["queryIndices"] == [0, 1]
    assert abs(out["results"][0]["batchScore"] - 2 / 61) < 1e-7


def batch_partial_status():
    from utils.search_selection import batch_search
    def search(q):
        if q == "bad":
            raise RuntimeError("unavailable")
        return {"fused": [{"filePath": q + ".py", "line": 2}], "status": {"warnings": ["stale"]}}
    out = batch_search(search, ["good", "bad"], 5, "compact")
    assert out["partial"] is True and out["errors"] == {"1": "unavailable"}
    assert out["warnings"] == {"0": ["stale"]} and len(out["results"]) == 1
    assert not batch_search(search, ["good"], 5, "compact")["partial"]


def normalization_path_alias():
    from utils.search_normalization import normalize_search_hit, normalize_search_result
    for key in ("filePath", "path", "file"):
        hit = {key: "src/a.py", "startLine": "3", "custom": 42}
        out = normalize_search_hit(hit)
        assert out["filePath"] == "src/a.py" and out["custom"] == 42
        assert out["location"]["startLine"] == 3
        assert normalize_search_result({"hits": [hit]})["hits"][0] == out


def text_newlines():
    from utils.text_normalization import normalize_vscode_text, position_to_offset, offset_to_line_and_column
    text = "a\r\né\rb\n"
    assert normalize_vscode_text(text) == "a\né\nb\n"
    for offset, (line, col) in enumerate([(1,1),(1,2),(2,1),(2,2),(3,1),(3,2),(4,1)]):
        assert position_to_offset(text, line, col) == offset
        assert offset_to_line_and_column(text, offset) == (line, col)


def anchor_ambiguity():
    from utils.text_normalization import resolve_anchor_edit_offsets
    fails(resolve_anchor_edit_offsets, "begin\nx\nbegin\ny\nend", "begin", "end")
    text = "prefix\nbegin\nx\nend\nsuffix"
    a, b, body = resolve_anchor_edit_offsets(text, "begin", "end", "x\n")
    assert body == text[a:b] == "x\n"
    fails(resolve_anchor_edit_offsets, text, "begin", "end", "wrong")


def snapshot_integrity():
    from context_collection.ranges import build_source_blocks
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        _, file, ranges = fixture(root)
        bad = {**file, "fileSha256": "0" * 64}
        out, warnings, files = build_source_blocks(root, ranges, [bad])
        assert not out and not files and any("digest" in w for w in warnings)
        out, _, files = build_source_blocks(root, ranges, [file])
        assert out and len(files) == 1


def range_overlap():
    from context_collection.ranges import build_source_blocks
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        _, file, ranges = fixture(root)
        out, _, _ = build_source_blocks(root, ranges, [file])
        assert len(out) == 1 and out[0]["content"] == "alpha\nbeta\ngamma"
        assert out[0]["priority"] == 100 and set(out[0]["reasons"]) == {"caller", "definition"}
        extra = {**ranges[0], "startLine": 4, "endLine": 4}
        out, _, _ = build_source_blocks(root, [*ranges, extra], [file])
        assert len(out) == 1 and out[0]["endLine"] == 4


def session_normalization():
    from session_context import normalize_chat_session_id
    assert normalize_chat_session_id(" .ab /漢?cd_9- ") == "ab-cd_9"
    assert normalize_chat_session_id("漢!?") == ""
    assert normalize_chat_session_id("A" * 200) == "A" * 96
    assert normalize_chat_session_id(None) == ""


def evidence_offset():
    with tempfile.TemporaryDirectory() as directory:
        collector, file, _ = fixture(Path(directory))
        cid = collector.collect("owner", "repo", "q")["contextId"]
        offset, parts = 0, []
        for _ in range(100):
            page = collector.evidence("owner", cid, "file-0", offset, 1000)
            assert page["offset"] == offset
            assert len(json.dumps(page, ensure_ascii=False, separators=(",", ":")).encode()) <= 1000
            parts.append(page["content"])
            if page["nextOffset"] is None:
                break
            assert page["nextOffset"] == offset + len(page["content"]) > offset
            offset = page["nextOffset"]
        else:
            raise AssertionError("pagination did not terminate")
        assert "".join(parts) == file["content"]


def manifest_symbol_spans():
    with tempfile.TemporaryDirectory() as directory:
        collector, _, _ = fixture(Path(directory))
        out = collector.collect("owner", "repo", "q", max_chars=5000)
        source = collector.expand("owner", out["contextId"], 0, 5000, response_mode="source")
        for page in (out, source):
            spans = page["sources"][0]["symbols"]
            assert [(s["name"], s["startLine"], s["endLine"]) for s in spans] == [("alpha",1,2), ("beta",2,3)]
        assert "content" not in out["sources"][0]


def portable_continuation():
    with tempfile.TemporaryDirectory() as directory:
        collector, _, _ = fixture(Path(directory))
        plain = collector.collect("a", "repo", "q")
        fails(collector.evidence, "b", plain["contextId"], "source-0", 0, 2000)
        data = collector.collect("a", "repo", "q", portable=True)
        cid, key = data["contextId"], data["continuationKey"]
        assert len(key) >= 32
        fails(collector.evidence, "b", cid, "source-0", 0, 2000, "wrong")
        page = collector.evidence("b", cid, "source-0", 0, 2000, key)
        assert page["content"] == "alpha\nbeta\ngamma"
        fresh = collector.expand("b", cid, 0, 2000, depth=3, continuation_key=key)
        assert fresh["continuationKey"] != key


def locations_mode():
    from utils.search_selection import validate_search_options, select_search_hits, batch_search
    validate_search_options(8, "locations")
    hit = {"file": "a.py", "repoId": "r", "symbol": "foo", "line": 4, "score": 0.7,
           "text": "secret" * 200, "processes": [{"id": "flow"}]}
    raw = {"exact_matches": [hit], "fused": [hit]}
    exact, ranked = select_search_hits(raw, 8, "locations")
    assert not ranked and len(exact) == 1
    item = exact[0]
    assert item["filePath"] == "a.py" and item["symbol"] == "foo" and item["score"] == 0.7
    assert not {"snippet", "snippetTruncated", "processes"} & item.keys()
    batch = batch_search(lambda _: raw, ["a", "b"], 8, "locations")
    assert len(batch["results"]) == 1 and batch["results"][0]["queryIndices"] == [0, 1]
    assert "snippet" not in batch["results"][0]
    assert "snippet" in select_search_hits(raw, 8, "compact")[0][0]
    assert "processes" in select_search_hits(raw, 8, "context")[0][0]
    fails(batch_search, lambda _: raw, ["a"], 8, "debug")


def context_summary_hash():
    from utils.search_normalization import summarize_vscode_context_items
    values = ["é\r\n🙂", "", "é\n🙂", None, 4]
    rows = summarize_vscode_context_items([{"kind": "file", "name": "a", "content": x, "contentSha256": "old"} for x in values])
    for value, row in zip(values, rows):
        assert "content" not in row and row["name"] == "a"
        if isinstance(value, str):
            assert row["contentSha256"] == sha(value) and row["contentLength"] == len(value)
        else:
            assert "contentSha256" not in row


def called_from(path, function, helper):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8-sig"))
    node = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == function)
    assert any(isinstance(n, ast.Call) and (getattr(n.func, "id", None) == helper or getattr(n.func, "attr", None) == helper)
               for n in ast.walk(node)), f"{function} must use {helper}"


def evidence_length_helper():
    from context_collection.store import evidence_lengths
    with tempfile.TemporaryDirectory() as directory:
        collector, file, _ = fixture(Path(directory))
        cid = collector.collect("owner", "repo", "q")["contextId"]
        snapshot = collector.store.get(cid, "owner")
        lengths = evidence_lengths(snapshot)
        assert lengths["source-0"] == len("alpha\nbeta\ngamma")
        assert lengths["file-0"] == len(file["content"])
        assert lengths["raw-0"] == len(snapshot.evidence["raw-0"])
        assert set(lengths) == set(snapshot.evidence) | set(snapshot.files) | {"source-0"}
        called_from("context_collection/selection.py", "batch_evidence", "evidence_lengths")
        page = collector.evidence_batch("owner", cid, {"source-0": 0}, 2000)
        assert page["items"][0]["content"] == "alpha\nbeta\ngamma"
        fails(collector.evidence_batch, "owner", cid, {"source-0": 10000}, 2000)


def search_hit_iterator():
    from utils.search_selection import iter_valid_hits, select_search_hits
    a, b, c, d = ({"filePath": f"{name}.py"} for name in "abcd")
    result = {"exact_matches": [None, a, {}], "fused": [b, a], "lexical": [c], "gitnexus": [d]}
    assert list(iter_valid_hits(result)) == [("exact_matches", a), ("fused", b), ("fused", a), ("lexical", c), ("gitnexus", d)]
    called_from("utils/search_selection.py", "select_search_hits", "iter_valid_hits")
    exact, ranked = select_search_hits(result, 3, "compact")
    assert exact == [a] and ranked == [b, c]


def navigation():
    value = json.loads((ROOT / "answer.json").read_text(encoding="utf-8"))
    entries = value["entries"]
    assert isinstance(entries, list) and len(entries) == len(TASK.navigation)
    actual = {(x["path"].replace("\\", "/"), x["symbol"]) for x in entries}
    assert actual == set(TASK.navigation), "Incorrect or missing source locations"
    for path, symbol in actual:
        tree = ast.parse((ROOT / path).read_text(encoding="utf-8-sig"))
        parts = symbol.split(".")
        scope = tree
        for part in parts:
            scope = next(n for n in scope.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == part)


if __name__ == "__main__":
    check = navigation if TASK.navigation else globals()[TASK.id.replace("-", "_")]
    suite = unittest.TestSuite([unittest.FunctionTestCase(check)])
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    raise SystemExit(0 if result.wasSuccessful() else 1)
