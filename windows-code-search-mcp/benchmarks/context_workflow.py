"""Compare live discovery workflows on known source-definition targets.

Run from windows-code-search-mcp with its FastMCP environment.
Optional tokenizer dependencies are benchmark-only, never loaded by the server.
"""
from __future__ import annotations

import argparse
import ast
import asyncio
import json
from pathlib import Path
import time
from uuid import uuid4

from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

ROOT = Path(__file__).resolve().parents[2]
CASES = [
    ("ranking", "extensions/search.py", ["_rerank_fused_hits", "_is_exact_match_hit", "_path_preference"]),
    ("paging", "context_collection/store.py", ["source_page", "read_evidence", "initial_metadata"]),
    ("schema refresh", "distributed/node_connection.py", ["_sync", "_fetch_schemas", "_install_schemas"]),
]


def normalize(path: str) -> str:
    return path.replace("\\", "/").casefold().removeprefix(ROOT.as_posix().casefold() + "/").removeprefix("./")


def targets(file: str, names: list[str]) -> dict:
    path = f"windows-code-search-mcp/{file}"
    lines = (ROOT / path).read_text(encoding="utf-8-sig").splitlines()
    result = {}
    for node in ast.walk(ast.parse("\n".join(lines))):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names:
            if node.name in result:
                raise ValueError(f"Ambiguous benchmark target: {node.name}")
            result[node.name] = (path, node.lineno, node.end_lineno, lines[node.lineno - 1:node.end_lineno])
    if set(result) != set(names):
        raise ValueError("Benchmark targets changed")
    return result


def verified(block: dict, expected: dict) -> set[str]:
    start, end = block.get("startLine", 0), block.get("endLine", 0)
    content = block.get("content", "")
    return {name for name, (path, a, b, lines) in expected.items()
            if normalize(block.get("filePath", "")) == normalize(path)
            and start <= a <= b <= end and content.splitlines()[a - start:b - start + 1] == lines}


def tokenizer(args):
    if args.tokenizer_file:
        from tokenizers import Tokenizer
        model = Tokenizer.from_file(args.tokenizer_file)
        return lambda text: len(model.encode(text, add_special_tokens=False).ids)
    if args.tiktoken_encoding:
        import tiktoken
        model = tiktoken.get_encoding(args.tiktoken_encoding)
        return lambda text: len(model.encode_ordinary(text))
    return None


class Meter:
    def __init__(self, client, count_tokens):
        self.client, self.count_tokens = client, count_tokens
        self.calls = self.response_bytes = self.argument_bytes = 0
        self.response_tokens = self.argument_tokens = 0
        self.seconds = 0.0

    async def call(self, tool, arguments):
        request = json.dumps(arguments, ensure_ascii=False, separators=(",", ":"))
        start = time.perf_counter()
        result = await self.client.call_tool(tool, arguments)
        self.seconds += time.perf_counter() - start
        raw = result.content[0].text
        self.calls += 1
        self.argument_bytes += len(request.encode())
        self.response_bytes += len(raw.encode())
        if self.count_tokens:
            self.argument_tokens += self.count_tokens(request)
            self.response_tokens += self.count_tokens(raw)
        return json.loads(raw)

    def result(self, found, expected):
        return {"calls": self.calls, "responseBytes": self.response_bytes, "argumentBytes": self.argument_bytes,
                "responseTokens": self.response_tokens if self.count_tokens else None,
                "argumentTokens": self.argument_tokens if self.count_tokens else None,
                "seconds": round(self.seconds, 3), "verified": sorted(found),
                "missing": sorted(set(expected) - found)}


async def search_paths(meter, names):
    data = await meter.call("batch_code_search", {"repo": "mcp", "queries": names, "limit": 12})
    return {normalize(x.get("filePath", "")) for x in data["results"]}


async def read_missing(meter, expected, found, visible):
    missing = set(expected) - found
    if not missing:
        return found
    undiscovered = {name for name in missing if normalize(expected[name][0]) not in visible}
    if undiscovered:
        visible |= await search_paths(meter, sorted(undiscovered))
    ranges = [{"filePath": p, "startLine": a, "endLine": b}
              for name, (p, a, b, _) in expected.items()
              if name in missing and normalize(p) in visible]
    if ranges:
        data = await meter.call("get_multiple_file_ranges", {"repo_root": str(ROOT),
                                "files_json": json.dumps(ranges, separators=(",", ":"))})
        for block in data["files"]:
            found |= verified(block, expected)
    return found


async def run_case(client, count, case, file, names, budget):
    expected = targets(file, names)
    baseline = Meter(client, count)
    paths = await search_paths(baseline, names)
    found = await read_missing(baseline, expected, set(), paths)
    results = {"baseline": baseline.result(found, expected)}
    for mode in ("source", "manifest"):
        meter = Meter(client, count)
        data = await meter.call("collect_code_context", {"repo": "mcp", "query": names[0],
                                "depth": 2, "seed_limit": 1, "limit": 12,
                                "response_mode": mode, "max_chars": budget})
        paths = {normalize(x.get("filePath", "")) for key in ("sources", "seeds", "fileEvidence")
                 for x in data.get(key, [])}
        found = set().union(*(verified(x, expected) for x in data["sources"]))
        initial = meter.response_bytes
        found = await read_missing(meter, expected, found, paths)
        results[mode] = {**meter.result(found, expected), "initialBytes": initial,
                         "candidateRanges": data["sourceCount"], "warningCount": data["warningCount"]}
    return {"case": case, **results}


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:18001/mcp")
    parser.add_argument("--max-chars", type=int, default=5000)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--tokenizer-file", help="Local Hugging Face tokenizer.json")
    group.add_argument("--tiktoken-encoding", help="Installed tiktoken encoding (may load encoding data)")
    args = parser.parse_args()
    count = tokenizer(args)
    print(json.dumps({"tokenizer": args.tokenizer_file or args.tiktoken_encoding,
                      "note": "Known target ranges from AST; verifies source coverage, not coding quality or billed tokens."}))
    transport = StreamableHttpTransport(args.url, headers={"X-OpenAI-Session": f"benchmark-{uuid4().hex}"})
    failed = False
    async with Client(transport) as client:
        for case, file, names in CASES:
            row = await run_case(client, count, case, file, names, args.max_chars)
            print(json.dumps(row), flush=True)
            failed |= any(row[mode]["missing"] for mode in ("baseline", "source", "manifest"))
    if failed:
        raise SystemExit("Benchmark source coverage incomplete")


if __name__ == "__main__":
    asyncio.run(main())
