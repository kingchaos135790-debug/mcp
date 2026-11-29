import assert from "node:assert/strict";
import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { test } from "node:test";
import { collectCodeCandidates } from "../dist/core/context-collector.js";
import { getSearchEngineConfig } from "../dist/core/config.js";
import { upsertIndexedRepository } from "../dist/core/repository-store.js";
import { hasRipgrep } from "../dist/lib/ripgrep-utils.js";

test("collector retains graph evidence, finds live definitions and references, and surfaces degraded graph", async (t) => {
  if (!(await hasRipgrep())) { t.skip("ripgrep is required for live references"); return; }
  const temp = await fs.mkdtemp(path.join(os.tmpdir(), "mcp-context-"));
  const prior = { ...process.env };
  try {
    const root = path.join(temp, "repo");
    await fs.mkdir(path.join(root, "tests"), { recursive: true });
    const source = "def caller():\n    return target()\n\ndef target():\n    return helper()\n\ndef helper():\n    return 1\n";
    await fs.writeFile(path.join(root, "code.py"), source);
    await fs.writeFile(path.join(root, "tests", "test_code.py"), "from code import target\ndef test_target():\n    assert target() == 1\n");
    const cli = path.join(temp, "fake-graph.mjs");
    await fs.writeFile(cli, `
      const command = process.argv[2];
      if (process.env.TEST_GRAPH_FAIL) { console.error("graph unavailable"); process.exit(1); }
      const symbol = { id: "target-id", uid: "target-id", name: "target", filePath: "code.py", startLine: 4, endLine: 5 };
      const caller = { uid: "caller-id", name: "caller", filePath: "code.py" };
      const helper = { uid: "helper-id", name: "helper", filePath: "code.py" };
      if (command === "query") console.log(JSON.stringify({ processes: [], process_symbols: [], definitions: [symbol], extra: "raw graph metadata" }));
      if (command === "context") console.log(JSON.stringify({ status: "found", symbol, incoming: { calls: [caller] }, outgoing: { calls: [helper] }, processes: [] }));
      if (command === "impact") console.log(JSON.stringify({ byDepth: { 1: [caller] }, pagination: { truncated: true } }));
    `);
    process.env.INDEX_ROOT = path.join(temp, "index");
    process.env.GITNEXUS_CLI_PATH = cli;
    process.env.GITNEXUS_NODE_EXE = process.execPath;
    await upsertIndexedRepository(getSearchEngineConfig(), {
      repoId: "fixture", repoName: "fixture", repoRoot: root, indexedAt: new Date().toISOString(), fileCount: 2,
      manifestPath: path.join(temp, "missing-manifest.json"), localLexicalIndexPath: path.join(temp, "missing-index.json")
    });
    const result = await collectCodeCandidates({ repo: "fixture", query: "target", depth: 2, seedLimit: 1, limit: 10 });
    assert.equal(result.coverage.exhaustive, false);
    assert.ok(result.ranges.some(x => x.reason === "incoming" && x.startLine === 1 && x.symbol === "caller"));
    assert.ok(result.ranges.some(x => x.reason === "outgoing" && x.startLine === 7 && x.symbol === "helper"));
    assert.ok(result.ranges.some(x => x.reason === "test-reference"));
    assert.ok(result.evidence.some(x => x.kind === "impact-upstream"));
    assert.ok(result.warnings.some(x => x.includes("impact-upstream incomplete")));
    assert.ok(result.evidence[0].result.graphEvidence[0].response.extra === "raw graph metadata");
    assert.equal(result.snapshots.find(x => x.filePath === "code.py").content, source);
    process.env.TEST_GRAPH_FAIL = "1";
    const fallback = await collectCodeCandidates({ repo: "fixture", query: "target", depth: 1, seedLimit: 1, limit: 10 });
    assert.ok(fallback.seeds.some(x => x.name === "target" && x.reason === "live-definition"));
    assert.ok(fallback.ranges.some(x => x.reason === "live-definition" && x.startLine === 4));
    assert.ok(fallback.warnings.some(x => x.includes("graph unavailable")));
    assert.ok(fallback.ranges.some(x => x.reason === "test-reference"));
  } finally {
    for (const key of Object.keys(process.env)) if (!(key in prior)) delete process.env[key];
    Object.assign(process.env, prior);
    await fs.rm(temp, { recursive: true, force: true });
  }
});
