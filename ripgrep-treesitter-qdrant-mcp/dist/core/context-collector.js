import fs from "node:fs/promises";
import path from "node:path";
import { createHash } from "node:crypto";
import { getSearchEngineConfig } from "./config.js";
import { readRepoManifest, resolveRepository } from "./repository-store.js";
import { collectLiveReferences } from "../lib/context-references.js";
import { hybridCodeSearch, lexicalCodeSearch } from "./search-engine.js";
import { runGitNexus, parseGitNexusJson } from "../lib/gitnexus-utils.js";
import { extractCodeChunks } from "../lib/tree-sitter-utils.js";
function candidate(hit, reason, priority) {
    const filePath = hit?.filePath || hit?.file_path || hit?.file || hit?.path;
    if (typeof filePath !== "string" || !filePath)
        return;
    return { filePath, name: hit.name || hit.symbol, uid: hit.uid || hit.symbolId,
        startLine: hit.startLine ?? hit.line, endLine: hit.endLine, reason, priority, matchText: typeof hit.text === "string" ? hit.text : undefined };
}
function related(value) {
    if (Array.isArray(value))
        return value;
    if (value && typeof value === "object")
        return Object.values(value).flatMap(related);
    return [];
}
function within(root, file) {
    const rel = path.relative(root, file);
    return !!rel && !path.isAbsolute(rel) && rel !== ".." && !rel.startsWith(".." + path.sep);
}
export async function collectCodeCandidates(payload) {
    const { repo, query, depth = 2, seedLimit = 3, limit = 30, includeCallers = true, includeCallees = true, includeTests = true } = payload;
    if (typeof repo !== "string" || !repo.trim() || typeof query !== "string" || !query.trim())
        throw new Error("repo and query are required");
    for (const [value, min, max] of [[depth, 1, 3], [seedLimit, 1, 5], [limit, 5, 50]])
        if (!Number.isInteger(value) || value < min || value > max)
            throw new Error("Invalid collection bounds");
    const repository = await resolveRepository(getSearchEngineConfig(), repo);
    if (!repository)
        throw new Error("Repository not found");
    const root = await fs.realpath(repository.repoRoot);
    const manifest = await readRepoManifest(repository.manifestPath);
    const snapshots = new Map();
    let snapshotBytes = 0;
    const readSnapshot = async (filePath) => {
        const file = await fs.realpath(path.resolve(root, filePath));
        if (!within(root, file))
            throw new Error("outside repository");
        let snap = snapshots.get(file);
        if (!snap) {
            const stat = await fs.stat(file);
            if (!stat.isFile())
                throw new Error("not a regular file");
            if (stat.size > 8 * 1024 * 1024)
                throw new Error("live source exceeds 8 MiB safety limit");
            if (snapshotBytes + stat.size > 48 * 1024 * 1024)
                throw new Error("collection source snapshot budget reached (48 MiB)");
            const bytes = await fs.readFile(file);
            if (bytes.length > 8 * 1024 * 1024 || snapshotBytes + bytes.length > 48 * 1024 * 1024)
                throw new Error("source grew beyond collection safety limits");
            snapshotBytes += bytes.length;
            const source = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes);
            const lines = source.split(/\r\n|\n|\r/);
            snap = { hash: createHash("sha256").update(bytes).digest("hex"), chunks: extractCodeChunks(file, source),
                lineCount: lines.length, lines, source };
            snapshots.set(file, snap);
        }
        return { file, snap };
    };
    const evidence = [];
    const warnings = [];
    const pendingReferenceFiles = [];
    const candidates = [];
    const add = (hit, reason, priority) => {
        const c = candidate(hit, reason, priority);
        if (c)
            candidates.push(c);
    };
    const record = (kind, target, result) => {
        evidence.push({ kind, target, result });
        if (result?.error || result?.partial || result?.pagination?.truncated || result?.status === "ambiguous" || result?.status === "not_found")
            warnings.push(kind + " incomplete for " + target);
        for (const warning of result?.status?.warnings || [])
            warnings.push(String(warning));
        if (result?.warning)
            warnings.push(String(result.warning));
        if (result?.epistemicBoundary || result?.epistemic_boundary || result?.confidence === "lower-bound")
            warnings.push(kind + " reports an epistemic boundary for " + target);
        return result;
    };
    const attempt = async (kind, target, run) => {
        try {
            return record(kind, target, await run());
        }
        catch (error) {
            const message = String(error.message || error);
            evidence.push({ kind, target, result: { error: message } });
            warnings.push(kind + " failed for " + target + ": " + message);
            return null;
        }
    };
    const search = await attempt("hybrid", query, () => hybridCodeSearch(query, limit, repository.repoId, true));
    if (!search)
        throw new Error(warnings.join("; "));
    for (const hit of search.fused || [])
        add(hit, "search", 85);
    for (const hit of search.gitnexus || [])
        add(hit, "graph-search", 80);
    for (const hit of search.lexical || [])
        add(hit, "lexical-search", 75);
    const scanned = new Set();
    const liveDefinitions = [];
    const scanName = async (name) => {
        if (scanned.has(name))
            return;
        scanned.add(name);
        const refs = await attempt("live-references", name, () => collectLiveReferences(root, name, limit, manifest?.coverage));
        if (!refs) {
            const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
            const fallback = await attempt("reference-fallback", name, () => lexicalCodeSearch(escaped, limit, repository.repoId, "sensitive"));
            for (const hit of fallback?.hits || [])
                add(hit, "reference-fallback", 78);
            warnings.push("Live reference scan failed; fallback is bounded and may be stale for " + name);
            return;
        }
        if (refs.cappedFiles.length)
            warnings.push("Per-file reference limit reached for " + name + " in " + refs.cappedFiles.length + " file(s); see raw evidence.");
        if (refs.unsupported)
            warnings.push("Some ripgrep matches could not be mapped to text source; see raw evidence.");
        const byFile = new Map();
        for (const hit of refs.hits) {
            if (!byFile.has(hit.file))
                byFile.set(hit.file, []);
            byFile.get(hit.file).push(hit);
        }
        const paths = [...byFile.keys()];
        // Prefer files with a declaration-looking line or a matching basename, not the first test with a reference.
        const rank = (file) => {
            const base = path.basename(file, path.extname(file));
            const lines = byFile.get(file);
            return (base === name ? 2 : 0) + (lines.some(h => /\b(def|function|class|struct|interface|enum|fn|func)\s+/.test(h.text)) ? 1 : 0);
        };
        paths.sort((a, b) => rank(b) - rank(a) || a.localeCompare(b));
        const fileLimit = Math.max(50, limit * 2);
        if (paths.length > fileLimit) {
            pendingReferenceFiles.push({ name, paths: paths.slice(fileLimit) });
            warnings.push("Reference file expansion limited for " + name + "; all returned match events remain in evidence.");
        }
        for (const filePath of paths.slice(0, fileLimit)) {
            const isTest = /(^|[\\/])tests?([\\/]|$)|(^|[\\/])test_|\.test\.|\.spec\./i.test(filePath);
            for (const hit of byFile.get(filePath))
                add(hit, isTest ? "test-reference" : "reference", isTest ? 92 : 78);
            try {
                const { file, snap } = await readSnapshot(filePath);
                for (const chunk of snap.chunks.filter(x => x.symbol === name)) {
                    liveDefinitions.push({ filePath: path.relative(root, file), name, startLine: chunk.startLine,
                        endLine: chunk.endLine, reason: "live-definition", priority: 100 });
                }
            }
            catch (error) {
                warnings.push("Live definition scan failed for " + filePath + ": " + error.message);
            }
        }
    };
    if (/^[\p{L}_$][\p{L}\p{N}_$]*$/u.test(query))
        await scanName(query);
    const seeds = [];
    const pendingSeeds = [];
    const seen = new Set();
    const graphPool = [...(search.gitnexus || []), ...(search.fused || [])]
        .map(h => candidate(h, "seed", 100)).filter((h) => !!h && !!h.name && h.name !== "file");
    const pool = [...graphPool, ...liveDefinitions];
    // Prefer exact identifiers, but keep other ranked seeds available in evidence.
    pool.sort((a, b) => Number(b.name === query) - Number(a.name === query));
    for (const seed of pool) {
        const key = path.resolve(root, seed.filePath).toLowerCase() + ":" + seed.name + ":" + (seed.startLine ?? "");
        if (seen.has(key))
            continue;
        seen.add(key);
        if (seeds.length < seedLimit)
            seeds.push(seed);
        else
            pendingSeeds.push(seed);
    }
    if (seen.size > seeds.length)
        warnings.push("Seed limit reached; other search hits were not graph-expanded.");
    if (!seeds.length)
        warnings.push("No graph symbol seeds; only lexical/search evidence available.");
    for (const seed of seeds) {
        candidates.push(seed);
        const target = seed.name;
        await scanName(target);
        const fileHint = path.relative(root, path.resolve(root, seed.filePath)).split(path.sep).join("/");
        const identity = seed.uid && !seed.uid.startsWith("--") ? ["--uid", seed.uid] : ["--file=" + fileHint, "--", target];
        const graph = async (kind, args) => parseGitNexusJson(await runGitNexus([kind, "--repo", repository.repoRoot, "--limit", String(limit), ...args, ...identity], 45_000, true));
        const ctx = await attempt("context", target, () => graph("context", []));
        if (ctx?.status === "found") {
            add(ctx.symbol, "definition", 100);
            if ([...Object.values(ctx.incoming || {}), ...Object.values(ctx.outgoing || {}), ctx.typed_properties, ctx.processes]
                .some(bucket => Array.isArray(bucket) && bucket.length >= limit))
                warnings.push("Context relationship limit may have been reached for " + target);
            if (includeCallers)
                for (const hit of related(ctx.incoming))
                    add(hit, "incoming", 95);
            if (includeCallees)
                for (const hit of related(ctx.outgoing))
                    add(hit, "outgoing", 90);
            for (const hit of related(ctx.typed_properties))
                add(hit, "type", 90);
        }
        else if (ctx)
            warnings.push("Unresolved context for " + target);
        if (depth > 1)
            for (const direction of [includeCallers && "upstream", includeCallees && "downstream"].filter(Boolean)) {
                const impact = await attempt("impact-" + direction, target, () => graph("impact", ["--direction", String(direction), "--depth", String(depth), ...(includeTests ? ["--include-tests"] : [])]));
                for (const hit of related(impact?.byDepth))
                    add(hit, String(direction), 70);
            }
    }
    for (const definition of liveDefinitions)
        candidates.push(definition);
    // Resolve stale index locations against live syntax. Preserve uncertain candidates in raw evidence.
    const ranges = [];
    const unresolved = [];
    for (const c of candidates.sort((a, b) => b.priority - a.priority)) {
        try {
            const { file, snap } = await readSnapshot(c.filePath);
            const named = c.name ? snap.chunks.filter(x => x.symbol === c.name) : [];
            const staleReference = !!(c.matchText && c.startLine && snap.lines[c.startLine - 1]?.trim() !== c.matchText.trim());
            if (staleReference) {
                warnings.push("Lexical location changed or could not be verified: " + c.filePath + ":" + c.startLine);
                unresolved.push(c);
            }
            const atLine = snap.chunks.filter(x => !staleReference && c.startLine && x.startLine <= c.startLine && x.endLine >= c.startLine)
                .sort((a, b) => (a.endLine - a.startLine) - (b.endLine - b.startLine));
            let selected = named.length === 1 ? named : named.length ? named : atLine.slice(0, 1);
            if (c.name && !named.length) {
                warnings.push("Live symbol not resolved: " + c.name + " in " + c.filePath);
                unresolved.push(c);
                // A stale line cannot safely identify a symbol. Return whole file rather than an arbitrary slice.
                selected = [];
            }
            if (!selected.length) {
                ranges.push({ filePath: path.relative(root, file), startLine: 1, endLine: snap.lineCount, fileSha256: snap.hash, reason: c.reason, priority: c.priority });
            }
            else
                for (const chunk of selected) {
                    ranges.push({ filePath: path.relative(root, file), startLine: chunk.startLine, endLine: chunk.endLine,
                        fileSha256: snap.hash, reason: c.reason, priority: c.priority,
                        ...(chunk.kind !== "file" ? { symbol: chunk.symbol, symbolKind: chunk.kind } : {}) });
                }
        }
        catch (error) {
            unresolved.push(c);
            warnings.push("Could not resolve " + c.filePath + ": " + error.message);
        }
    }
    if (!includeTests)
        warnings.push("Test-specific impact expansion disabled; test search hits may still be returned.");
    return { repoRoot: root, repoId: repository.repoId, ranges, evidence, unresolved, seeds,
        pendingSeeds, pendingReferenceFiles,
        snapshots: [...snapshots].map(([file, snap]) => ({
            filePath: path.relative(root, file), fileSha256: snap.hash, content: snap.source,
        })),
        warnings: [...new Set(warnings)], coverage: { exhaustive: false, depth, seedLimit, limit, indexedAt: repository.indexedAt, indexCoverage: manifest?.coverage,
            note: "Bounded graph and lexical retrieval; index coverage, dynamic references and search ranking can omit relevant code." } };
}
