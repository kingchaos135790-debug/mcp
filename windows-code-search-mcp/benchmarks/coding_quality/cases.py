"""Pinned real-source tasks; evaluator-only fault and reference definitions."""
from __future__ import annotations

from dataclasses import dataclass

BASE_REVISION = "e891f6104409c4e6901b3221043a9157449e2b0e"
SEARCH = "utils/search_selection.py"
NORMALIZE = "utils/search_normalization.py"
TEXT = "utils/text_normalization.py"
RANGES = "context_collection/ranges.py"
STORE = "context_collection/store.py"
SELECT = "context_collection/selection.py"
COLLECT = "context_collection/collector.py"
SESSION = "session_context.py"

Edit = tuple[str, str, str]


@dataclass(frozen=True)
class Task:
    id: str
    category: str
    prompt: str
    allowed: tuple[str, ...]
    mutations: tuple[Edit, ...] = ()
    reference: tuple[Edit, ...] = ()
    navigation: tuple[tuple[str, str], ...] = ()


def repair(id: str, prompt: str, *edits: Edit, category="bugfix") -> Task:
    return Task(id, category, prompt, tuple(dict.fromkeys(e[0] for e in edits)), edits)


TASKS = (
    repair("search-limit-type", "Search result limits must reject booleans as well as out-of-range integers. Preserve accepted integer limits and all existing search modes.",
           (SEARCH, "type(limit) is not int", "not isinstance(limit, int)")),
    repair("search-repository-identity", "Results for the same path and line in different repositories are being merged. Fix result identity while preserving same-repository deduplication and case-insensitive Windows paths.",
           (SEARCH, "return repo, str(PureWindowsPath(path)).casefold()", 'return "", str(PureWindowsPath(path)).casefold()')),
    repair("search-unknown-symbol", "Search results without a line range must retain distinct symbols in the same file. Results with the same known line range must still deduplicate.",
           (SEARCH, 'symbol = str(hit.get("symbol") or "") if start is None else ""', 'symbol = ""')),
    repair("batch-query-normalization", "Duplicate queries, including whitespace variants, trigger redundant searches and incorrect query indices. Restore stable normalized deduplication without altering reciprocal-rank scoring.",
           (SEARCH, "queries = list(dict.fromkeys(query.strip() for query in queries))", "queries = [query.strip() for query in queries]"),
           category="regression"),
    repair("batch-partial-status", "A batch with one failed query incorrectly reports complete success. Preserve successful hits, query-indexed errors and warnings, and accurately report partial failure.",
           (SEARCH, '"partial": bool(errors)', '"partial": False'), category="regression"),
    repair("normalization-path-alias", "Some backend hits using the file field lose their canonical filePath. Preserve all supported path aliases and existing metadata.",
           (NORMALIZE, 'hit.get("filePath") or hit.get("path") or hit.get("file")', 'hit.get("filePath") or hit.get("path")')),
    repair("text-newlines", "Guarded edits against legacy CR-only and CRLF files calculate inconsistent offsets. Normalize both newline conventions to LF without changing other characters.",
           (TEXT, 'return content.replace("\\r\\n", "\\n").replace("\\r", "\\n")', 'return content.replace("\\r\\n", "\\n")')),
    repair("anchor-ambiguity", "An edit with a start anchor that occurs twice is incorrectly accepted. Reject ambiguous anchors while allowing a unique exact line and retaining expected-body checks.",
           (TEXT, "if len(start_anchor_line_indexes) > 1:", "if len(start_anchor_line_indexes) > 2:")),
    repair("snapshot-integrity", "A code snapshot with an incorrect SHA-256 is being accepted. Reject corrupt source and associated ranges, preserve valid snapshots, and emit a useful warning.",
           (RANGES, 'if digest != item["fileSha256"]:', 'if not item["fileSha256"]:')),
    repair("range-overlap", "Context collection duplicates overlapping or adjacent source ranges. Merge ranges correctly, retaining all reasons, highest priority and exact source.",
           (RANGES, 'if merged and start <= merged[-1]["endLine"] + 1:', 'if merged and start == merged[-1]["endLine"] + 1:')),
    repair("session-normalization", "Untrusted session identifiers are not being normalized. Restore permitted characters, empty-input handling and the length bound.",
           (SESSION, 'normalized = _SESSION_ID_PATTERN.sub("-", normalized).strip("-.")', 'normalized = normalized.strip("-.")')),
    repair("evidence-offset", "Continuation reads repeat previously returned source instead of returning the next Unicode character range. Fix pagination for multi-byte text and respect the serialized UTF-8 response budget.",
           (STORE, '"content": data[offset:end]', '"content": data[:end]'), category="regression"),
    repair("manifest-symbol-spans", "Merged source evidence and compact manifests have lost the individual symbol spans needed for targeted reads. Restore all verified symbol spans in merged blocks and manifest descriptors. Do not include source bodies in manifest mode.",
           (RANGES, 'block["symbols"].update(symbols)', 'block["symbols"].clear()'),
           (SELECT, 'symbols = snapshot.sources[i].get("symbols", [])', 'symbols = []'),
           category="cross-file repair"),
    repair("portable-continuation", "Opt-in portable continuation no longer works across stateless requests. Restore secure key creation and verification, while ordinary contexts remain session-bound and invalid keys are rejected.",
           (COLLECT, 'secrets.token_urlsafe(32) if portable else ""', '""'),
           (STORE, '(item.owner != owner and not portable)', '(item.owner != owner)'),
           category="cross-file repair"),
    Task("locations-mode", "feature", "Add a locations response mode to hybrid and batch search selection. It must retain canonical locations, symbols, ranking metadata and deduplication, but omit snippet, snippetTruncated and processes. Preserve compact/context/debug behavior and batch debug rejection.",
         (SEARCH,), reference=(
             (SEARCH, '{"compact", "context", "debug"}', '{"compact", "context", "debug", "locations"}'),
             (SEARCH, 'must be compact, context, or debug', 'must be compact, context, debug, or locations'),
             (SEARCH, 'if isinstance(snippet, str) and snippet:', 'if response_mode != "locations" and isinstance(snippet, str) and snippet:'),
         )),
    Task("context-summary-hash", "feature", "Add contentSha256 to summarized VS Code context items with string content, hashing the original UTF-8 text (including newline style and empty strings). Do not expose content or claim a digest for non-string content. Preserve existing metadata.",
         (NORMALIZE,), reference=(
             (NORMALIZE, "from __future__ import annotations\n", "from __future__ import annotations\n\nimport hashlib\n"),
             (NORMALIZE, 'summary["contentLength"] = len(content)', 'summary["contentSha256"] = hashlib.sha256(content.encode("utf-8")).hexdigest()\n            summary["contentLength"] = len(content)'),
             (NORMALIZE, 'else:\n            summary["contentLength"] = 0', 'else:\n            summary.pop("contentSha256", None)\n            summary["contentLength"] = 0'),
         )),
    Task("evidence-length-helper", "cross-file refactor", "Extract a reusable evidence_lengths(snapshot) helper in context_collection.store that maps every raw, file and source evidence ID to its Unicode character length. Make batch_evidence use that helper rather than owning its own implementation. Preserve all validation, continuation and budget behavior.",
         (STORE, SELECT), reference=(
             (STORE, "def read_evidence(snapshot:", 'def evidence_lengths(snapshot: ContextSnapshot) -> dict[str, int]:\n    lengths = {key: len(value) for key, value in snapshot.evidence.items()}\n    lengths.update({key: len(value["content"]) for key, value in snapshot.files.items()})\n    lengths.update({value["evidenceId"]: len(value["content"]) for value in snapshot.sources})\n    return lengths\n\n\ndef read_evidence(snapshot:'),
             (SELECT, "_validate_budget, read_evidence", "_validate_budget, read_evidence, evidence_lengths"),
             (SELECT, 'lengths = {key: len(value) for key, value in snapshot.evidence.items()}\n    lengths.update({key: len(value["content"]) for key, value in snapshot.files.items()})\n    lengths.update({value["evidenceId"]: len(value["content"]) for value in snapshot.sources})', "lengths = evidence_lengths(snapshot)"),
         )),
    Task("search-hit-iterator", "refactor", "Extract an iter_valid_hits(result) generator yielding (section, hit) pairs in exact_matches, fused, lexical, gitnexus priority order; skip non-dicts and pathless hits. Use it in select_search_hits. Keep deduplication, limits, result ordering and modes unchanged.",
         (SEARCH,), reference=(
             (SEARCH, "def select_search_hits(result:", '''def iter_valid_hits(result: dict):
    for section in ("exact_matches", "fused", "lexical", "gitnexus"):
        for hit in result.get(section) or []:
            if isinstance(hit, dict) and (hit.get("filePath") or hit.get("file") or hit.get("path")):
                yield section, hit


def select_search_hits(result:'''),
             (SEARCH, '''    for section in ("exact_matches", "fused", "lexical", "gitnexus"):
        for hit in result.get(section) or []:
            if not isinstance(hit, dict) or not (hit.get("filePath") or hit.get("file") or hit.get("path")):
                continue
            identity = hit_identity(hit)
            if identity in seen:
                continue
            seen.add(identity)
            target = exact if section == "exact_matches" else ranked
            target.append(compact_hit(hit, response_mode))
            if len(exact) + len(ranked) >= limit:
                return exact, ranked''', '''    for section, hit in iter_valid_hits(result):
        identity = hit_identity(hit)
        if identity in seen:
            continue
        seen.add(identity)
        target = exact if section == "exact_matches" else ranked
        target.append(compact_hit(hit, response_mode))
        if len(exact) + len(ranked) >= limit:
            return exact, ranked'''),
         )),
    Task("navigate-context", "navigation", "Trace the context collection pipeline. Identify the function or method for each responsibility: registration of the public context tools, collecting candidates from the engine, merging verified source ranges, and paging a compact manifest. Write answer.json as a JSON object with an entries array of exactly four objects, each containing a repository-relative path and symbol (bare function name or Class.method). Do not modify source.",
         (), navigation=(("extensions/code_context.py", "CodeContextExtension.register"), (COLLECT, "ContextCollector.collect"), (RANGES, "build_source_blocks"), (SELECT, "manifest_page"))),
    Task("navigate-edit-guards", "navigation", "Trace guarded source editing. Identify the functions responsible for applying a direct file edit, applying a multi-anchor file edit, translating a line and column to an offset, and resolving exact start/end anchors to offsets. Write answer.json as a JSON object with an entries array of exactly four objects, each containing a repository-relative path and symbol (bare function name or Class.method). Do not modify source.",
         (), navigation=(("extensions/file_edits.py", "apply_direct_file_edit"), ("extensions/file_edits.py", "apply_multi_anchor_file_edit"), (TEXT, "position_to_offset"), (TEXT, "resolve_anchor_edit_offsets"))),
)
BY_ID = {task.id: task for task in TASKS}
assert len(BY_ID) == len(TASKS) == 20
