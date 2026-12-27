# windows-code-search-mcp

Single MCP server that combines:

- Windows desktop/system tools from `Windows-MCP`
- [FL Studio tools and controller setup](extensions/fl_studio/README.md) for playback, channels, mixer, plugins, arrangement and Piano roll
- code search/indexing tools from `ripgrep-treesitter-qdrant-mcp`

It reuses the Windows-MCP OAuth environment format and does not modify the original `Windows-MCP` source tree.

For multiple devices, use `MCP_ROLE=node` on each Windows machine and `MCP_ROLE=gateway`
at the public endpoint. Standalone remains the default. See [distributed setup](DISTRIBUTED_MCP_SETUP.md)
for the node/gateway launchers, SSH configuration, validation and operational limits.

## Files and packages

- `server.py` - integrated FastMCP server entrypoint
- `server_app.py` - application composition and lifecycle orchestration
- `server_extensions.py` - thin compatibility and composition layer for MCP feature registration
- `server_runtime.py` - thin compatibility re-export layer for the `runtime` package
- `server_config.py` - thin compatibility re-export layer for the `config` package
- `server_vscode_bridge.py` - thin compatibility re-export layer for the `vscode_bridge` package
- `extensions/` - feature registration modules for search, desktop, VS Code session, and VS Code edit tools
- `runtime/` - shared runtime services such as `ServerContext`, the search bridge, and repository auto-indexing
- `config/` - config models, environment loading, managed-repository helpers, and OAuth persistence
- `vscode_bridge/` - internal bridge package for bridge models, state, transport, and server orchestration
- `utils/` - extracted helper modules for normalization and file-range behavior
- `repo_manager.py` - local folder-picker GUI for managed repo paths
- `DISTRIBUTED_MCP_IMPLEMENTATION_PLAN.md` - implementation plan for gateway/node deployment across multiple devices
- `managed-repositories.json` - local persisted repo config
- `oauth-state.json` - local persisted OAuth provider state
- `vscode-bridge-extension` - starter VS Code extension for context-window and IDE bridge sync
- `..\\launch_windows_code_search_chatgpt_python.bat` - ChatGPT/OAuth launcher
- `..\\open_windows_code_search_repo_manager.bat` - open the local repo manager window

## Toolsets

Core Windows and search tools stay directly available. Integrations share two MCP tools. These examples show the JSON arguments for each call.

| Action | Tool | Arguments |
| --- | --- | --- |
| List integrations | `get_toolset` | `{}` |
| Browse members | `get_toolset` | `{"toolset":"fl_studio"}` |
| Search members | `get_toolset` | `{"toolset":"fl_studio","query":"mixer"}` |
| Inspect schema and safety hints | `get_toolset` | `{"toolset":"fl_studio","tool_name":"fl_get_mixer_track_info"}` |
| Run a member | `call_toolset_tool` | `{"toolset":"fl_studio","tool_name":"fl_get_mixer_track_info","arguments":{"track":0}}` |

Use `next_offset` as the next `offset` until it is null. Pages default to 20 entries and allow up to 25. Omit `arguments` for tools with no inputs. On the gateway, pass the same top-level `device_id` for discovery and execution. See [device permissions](DISTRIBUTED_MCP_SETUP.md).

### Computer use

Browse `get_toolset` with `{"toolset":"computer_use"}`. Run `Screenshot` via
`call_toolset_tool` to get a PNG and capture ID, then run `Click` with
`{"capture_id":"...","x":100,"y":200}` as its arguments. Coordinates are pixels in the
returned image, not the original screen. IDs are single-use and expire after 90 seconds.
Use `RunSteps` for up to 12 actions against one screenshot: click, type_text, key and wait.
For example, the arguments to click a visible search box, type a query and submit:

```json
{"capture_id":"...", "steps":[{"action":"click","x":100,"y":200},
  {"action":"type_text","text":"Surge XT"}, {"action":"key","shortcut":"ENTER"}]}
```

Coordinates must remain unchanged relative to the original screenshot. Input is restricted to
the captured foreground window in a batch; changed targets or keyboard focus stop execution.
The result reports partial progress and supplies a fresh screenshot when possible. Do not
automatically retry blocked actions. Inspect unexpected dialogs before continuing.
Use `InputStatus` to diagnose locked or inaccessible desktops. Minimized windows and secure
desktops cannot be controlled, and Windows may reject higher-integrity targets.

To add another integration, register `Toolset("name", "description", YourExtension())` inside the existing `ToolsetsExtension` in `server.py`. Each extension registers its tools on a private FastMCP server. Names may repeat across toolsets.

### Timing and screen recording

`sync` works with permitted tools on one PC. Omit `toolset` for core tools. Use
`RunParallel` for concurrent calls, `ScheduleAction` for a single delayed call, or
`RunSynchronized` for an ordered plan. Each plan supports 1-8 actions with up to
60 seconds of scheduled delay. All three wait for results. `GetTimingReport`
accepts a `run_id` for 10 minutes (last 64 runs). Reports exclude arguments and results.

Example for a stopped FL project with a verified window handle, using `call_toolset_tool`:

```json
{
  "toolset": "sync",
  "tool_name": "RunSynchronized",
  "arguments": {
    "actions": [
      {"toolset": "recording", "tool_name": "StartRecording",
       "arguments": {"source": "window", "hwnd": 12345, "fps": 30, "max_seconds": 15}},
      {"toolset": "fl_studio", "tool_name": "fl_play", "after": [0], "offset_ms": 250}
    ]
  }
}
```

Replace the example HWND. Check transport state first because `fl_play` toggles playback.
Actions share a local target time unless `after` lists earlier zero-based action indices.
Offsets start when the last prerequisite returns. Explicit errors and negative readiness
checks skip dependent actions. A direct dependency on `StartRecording` also checks that
capture is still active before dispatch. Cancelling the batch stops recordings it started.
Other completed effects remain. Check results before retrying. Existing input and FL locks
still apply. Dispatch timestamps measure local calls, not visible or audible onset.

`recording` runs independently and writes silent MJPEG AVI and JSON frame timestamps
to `E:\Recordings\Windows-MCP` (fallback `~/Videos/Windows-MCP`). Set
`MCP_RECORDING_DIR` to override. Select a window by HWND, a `region` with
`[left, top, width, height]` in physical desktop pixels, or explicitly select `desktop`
for all monitors. Window capture stops on minimize, resize, reparenting or black capture.

- `StartRecording` returns a `recording_id` after writing the first frame. One active
  recording per node, 1-60 target FPS, 300 seconds or 1 GiB maximum. No audio.
- `GetRecordingStatus` reports active state and repeated frames. `StopRecording`
  finalizes early. Use the ID in the same session. IDs last up to an hour after
  completion (last 12 jobs, until restart). Saved files remain on disk.
- `GetFrames` returns the latest image while recording. Once stopped, inspect up to
  six frames by `start_frame` or `start_ns`. For `ExportClip`, pass the second action's
  `dispatch_ns` as `start_ns` or choose a verified zero-based frame. The original stays
  intact. `end_frame` is exclusive. Repeated frames retain their source timestamps.

Restart the gateway before the node when deploying. Restricted devices must allow
both the sync member and every nested tool. Put `device_id` only at the outer level.

## Extending the server

The server now composes features through extension classes instead of registering
everything in one monolithic file.

- add new MCP functionality by creating another extension in `extensions/` and keep `server_extensions.py` as the thin composition layer
- register it in `server.py` when constructing `ServerApp`
- use `ServerContext` from `server_runtime.py` to access shared services like the search bridge, auto-indexer, desktop service, or analytics

This keeps future features isolated from startup/shutdown wiring and avoids adding more global state.

## Running tests

From this directory, run `python tests/run_isolated.py` using the server virtual environment. Legacy test modules install global stubs, so the runner isolates them in separate processes.

## File editing tools

The server exposes a compact direct-on-disk inspection/edit surface and does not register the older VS Code editing wrappers.

MCP tools exposed for direct file inspection and edits:

- `get_file_range`
- `get_multiple_file_ranges`
- `replace_range_or_anchor`
- `multi_anchor_file_edit`

Operational notes:

- Treat search hits, old line numbers, and earlier file reads as navigation hints only. Re-read exact numbered lines with `get_file_range` or `get_multiple_file_ranges` immediately before each write.
- Use `replace_range_or_anchor` for normal edits. It supports a unique `expected_text` match, exact start/end anchors, or an explicit line/column range. It also accepts `expected_sha256` from the read tools and supports `dry_run`.
- Use `multi_anchor_file_edit` for one logical change that replaces several anchored bodies in one validated request. All anchor ranges are resolved before any file is written, and overlapping ranges are rejected.
- After a successful edit, re-read the affected range before issuing the next dependent write.

Search result normalization:

- `hybrid_code_search` returns normalized `filePath` and `snippet` fields when available.
- Hybrid search internally combines GitNexus graph and lexical search, adds `exact_matches` for strong live lexical matches, and annotates result sources such as `gitnexus_index`, `live_lexical`, and `hybrid_fused`.
- Search result locations are navigation hints; use `get_file_range` to obtain fresh numbered lines before editing.

### Direct edit workflow

1. Read the exact numbered lines with `get_file_range`, or read several files with `get_multiple_file_ranges`.
2. Use `replace_range_or_anchor` with `expected_text`, exact anchors, or line/column coordinates. Prefer `expected_sha256` when a fresh read supplied it.
3. Use `dry_run=true` when you want to verify the selected anchor/range without writing.
4. For several anchored replacements, use `multi_anchor_file_edit` and include `expectedBody` for each changed body when available.

Recommended tool selection:

| Goal | Preferred tool | Why |
| --- | --- | --- |
| Read one file before editing | `get_file_range` | returns fresh numbered lines, metadata, and a content hash |
| Read several files before coordinated edits | `get_multiple_file_ranges` | batches fresh numbered reads |
| Replace one guarded range using text, anchors, or coordinates | `replace_range_or_anchor` | consolidates the former single-edit variants and supports hash guards/dry-run |
| Replace several anchored bodies | `multi_anchor_file_edit` | validates the full batch before writing |

## Deterministic code context

Use batch search for already-known identifiers; use graph collection when discovering
callers, callees, tests or unfamiliar relationships. This routing decision stays with
the coding agent rather than guessing from the wording of a query.

- `collect_code_context(repo, query, depth=2, seed_limit=3, limit=30, max_chars=5000)`
  returns a compact manifest of source locations, evidence IDs and relationship reasons
  by default. Set `response_mode="source"` to include exact source bodies.
- Read only relevant ranges with `get_multiple_file_ranges` (live source) or
  `get_context_evidence_batch(context_id, requests={"source-0":0,"source-2":0})`
  (immutable evidence). A batch accepts up to eight IDs; pass `nextRequests` until empty.
  `get_context_evidence` supports a single ID, including original files and raw graph JSON.
  Concatenate content by `nextOffset`; offsets count Unicode characters.
- Page descriptors with `expand_code_context(context_id, cursor=nextCursor)`.
  Switch between manifest and source views with `response_mode`. For fresh graph
  expansion, set depth, seed_limit, limit, direction or focus_symbol with cursor=0.
- Read `manifestEvidenceId` for all warnings, pending seeds/files and complete evidence
  descriptors. `max_chars` bounds UTF-8 response bytes (1,000–100,000; batch minimum
  2,000). The 5,000-byte default is intended for constrained connectors.
- Keep the same node and session. For stateless clients without a stable session header,
  opt in with `portable=true` and pass the returned secret `continuationKey` as
  `continuation_key` on subsequent calls. Do not share or log this bearer secret.
  Fresh expansion issues a new key. Other contexts remain session-bound.
- Snapshots expire after 30 minutes or earlier eviction (32 contexts/128 MiB).
  Exact UTF-8 files, hashes and raw backend responses remain available in evidence.
  Reread stale source and use hash guards before editing.

Collection is bounded, not exhaustive. Dynamic references, index coverage, seed/file
limits and timeouts may omit dependencies. Inspect warnings and use targeted search
or fresh expansion for unresolved items. No LLM is required.

Run `python benchmarks/context_workflow.py` against the local node for reproducible
byte, latency and exact-source checks. Optional `--tokenizer-file` (local tokenizer.json)
or `--tiktoken-encoding` counts actual tokens for that encoding; these are benchmark-only
dependencies, not production server dependencies.

For paired coding-quality evaluation (20 isolated tasks, regression tests and actual usage
reports), see [benchmarks/coding_quality/README.md](benchmarks/coding_quality/README.md).

## Workspace summary tools

The server exposes one read-only Git workspace summary tool:

- `workspace_patch_summary` summarizes current Git status, changed files, diff stats, staged changes, and optionally a bounded raw diff.

Use it after a series of edits or before handoff to report the current patch.

## Windows system tools

Only these Windows-side tools are registered by the integrated server:

- `PowerShell`
- `FileSystem`

Desktop/UI automation tools such as `Screenshot`, `Snapshot`, `Click`, `Type`, `Scroll`, `Move`, `Shortcut`, `MultiSelect`, `MultiEdit`, `Clipboard`, `Process`, `Notification`, `Registry`, `App`, `Scrape`, and `Wait` are not registered.

## Launcher behavior

`launch_windows_code_search_chatgpt_python.bat` now:

- validates the integrated server, Windows-MCP, search engine, and project-local GitNexus runtime paths
- exports `QDRANT_URL`, `QDRANT_COLLECTION`, and `INDEX_ROOT`
- receives `INDEX_ROOT` from the shared `mcp.paths.env` configuration for search manifests and local lexical indexes
- builds the TypeScript search core before starting the Python MCP host
- logs runtime diagnostics to the console, and to `windows-code-search-mcp-runtime.log` when `MCP_LOG_DIR` is set
- logs startup index status for each managed repository, including incremental `changedFiles`, `unchangedFiles`, and `deletedFiles`

## Search engine bridge

The Python server shells out to:

- `E:\\Program Files\\mcp\\ripgrep-treesitter-qdrant-mcp\\dist\\cli\\run-core.js`

That keeps the TypeScript repository focused on the search/index core instead of acting as the MCP host for this combined setup.

## Search capabilities

The integrated MCP exposes these search-side tools:

- `hybrid_code_search`
- `batch_code_search`
- `server_health`
- `add_indexed_repository`
- `remove_indexed_repository`
- `list_indexed_repositories`

`hybrid_code_search` combines GitNexus graph and lexical retrieval, supplements live lexical matches, and reranks fused results. Default `response_mode="compact"` returns at most `limit` unique hits across `exact_matches` and `fused` (including raw fallbacks); snippets are capped at 240 characters. Use `context` for 800-character snippets or `debug` for legacy raw sections. Search warnings and candidate counts remain available.

`batch_code_search(queries, repo, limit=12, response_mode="compact")` accepts up to eight queries, deduplicates them and merges results with reciprocal rank fusion. Results include zero-based `queryIndices` into the returned queries; errors and warnings are keyed by query index. It supports compact and context modes. Use a single query for exact lookups.

File reads now return source once in `content`, with `startLine`, `endLine` and `contentSha256` unchanged. Count lines starting at `startLine`; pass the hash as `expected_sha256` for a guarded edit of the same range. Set `include_lines=true` on either file-range tool for legacy numbered arrays and edit hints.

The graph lane replaces Qdrant semantic retrieval. Debug responses use `gitnexus` instead of `semantic`; candidate counts use `gitnexusCandidates`. Symbol locations are preserved in all modes; use context or debug for execution-flow metadata. No embedding model or Qdrant service is required. Indexing has a separate `SEARCH_INDEX_TIMEOUT_SECONDS` budget (default at least 2160 seconds); searches keep `SEARCH_ENGINE_TIMEOUT_SECONDS`. Missing or locked graph indexes produce a warning and lexical results. Restart the MCP server after updating so its tool description and response normalization reload. Startup indexing builds GitNexus graphs for enabled repositories; use the repository manager to migrate repositories with startup indexing disabled.

`add_indexed_repository` enrolls or updates a managed repository without restarting the MCP server. By default it indexes immediately (`index_now=true`), enables file watching (`watch=true`), and refreshes the active watcher after the repository is saved. It also exposes the managed coverage options used by startup and watch indexing.

`remove_indexed_repository` removes a repository from managed auto-indexing, deletes its indexed data through the search engine, and refreshes the active watcher set. The `reference` argument accepts the managed repository root or a unique repository folder name.

`list_indexed_repositories` remains available so clients can discover repository names, IDs, and roots for repo-scoped lookup. Repo scoping accepts a repository root, repo name, or repo id when it resolves uniquely.

Lower-level index diagnostics remain runtime or external index-management operations rather than agent-facing MCP tools.

Current hybrid-search caveat:

- if indexed test files contain the exact query text, lexical hits from `tests/` can still outrank the product code
- wrapper reranking reduces irrelevant helper matches, but it does not replace index-time exclusion rules for `tests/`, generated files, or other non-product content
- for the cleanest results, prefer repo scoping and appropriate index coverage/exclusion settings

## Auto indexing workflow

The file watcher excludes this server's logs, repository status file, OAuth state file, and index artifacts to avoid indexing loops when the MCP workspace is itself managed.

The auto-indexer runtime remains enabled because it owns startup indexing and file-change incremental reindexing. Removing that runtime would disable automatic reindexing when watched repositories change.

Managed repository config:

- `E:\\Program Files\\mcp\\windows-code-search-mcp\\managed-repositories.json`

Behavior:

- repositories with `auto_index_on_start=true` are incrementally indexed when the MCP server starts
- repositories with `watch=true` are watched for file changes and incrementally reindexed by the runtime watcher
- managed coverage settings such as `include_docs`, `include_generated`, `extra_extensions`, include/exclude globs, and `max_file_bytes` are reused for startup/watch indexing
- startup and watch-driven results are written back into `managed-repositories.json`
- `add_indexed_repository` can enroll or update a repository at runtime; its default `index_now=true` indexes immediately and then rebuilds the watcher set, so no MCP server restart is required
- `remove_indexed_repository` removes a managed repository, cleans its indexed data, and rebuilds the watcher set without restarting the MCP server

Use `add_indexed_repository` and `remove_indexed_repository` for agent-driven repository enrollment and removal. Other lifecycle or diagnostic operations can still be performed through the managed config, `open_windows_code_search_repo_manager.bat`, launcher configuration, or separate index-management tooling.

Search/index data locations:

- managed repo config: `managed-repositories.json` beside the server
- manifest and lexical index root: `<INDEX_ROOT>` from `mcp.paths.env`
- GitNexus graph and registry root: `<INDEX_ROOT>\gitnexus`

## Authentication, restart behavior, and multi-chat isolation

### Current authentication model

The current OAuth provider is token-based, not connection-based, and token state is now persisted locally so it can survive Python server restarts.

Relevant implementation details:

- `server_config.py` now builds auth with `PersistentStaticClientOAuthProvider` or `PersistentInMemoryOAuthProvider`
- both wrappers persist the underlying FastMCP in-memory OAuth state to disk and reload it on startup
- the default state file is `E:\\Program Files\\mcp\\windows-code-search-mcp\\oauth-state.json`
- you can override the location with `OAUTH_STATE_PATH`

Practical consequences:

- bearer tokens are not tied to one TCP connection
- a plain Cloudflare tunnel reconnect should not invalidate auth by itself if the Python server process stays alive and the public base URL is unchanged
- a Python server restart should preserve existing OAuth clients, authorization codes, access tokens, and refresh tokens by reloading the persisted state file
- if the state file is deleted, corrupted, or was never populated before the restart, clients can still see `401 Unauthorized` and may need to complete OAuth again once

### Tunnel reconnects versus server restarts

Observed behavior can look connection-based even though it is process-lifetime based.

Use this rule of thumb:

- tunnel reconnect only: auth should usually continue to work if the MCP server process did not restart
- MCP server restart: auth should usually continue to work because token state is now persisted and reloaded on startup

In practice, one fresh successful OAuth flow may still be needed after deploying this change so the persisted state file is populated for future restarts.

### OAuth discovery metadata and tunnel origin requirements

The server now exposes both standard OAuth discovery endpoints:

- `/.well-known/openid-configuration`
- `/.well-known/oauth-authorization-server`

These endpoints return metadata derived from `OAUTH_BASE_URL`, including the issuer, authorization endpoint, token endpoint, supported grant types, supported response types, supported PKCE method, token endpoint auth method, and configured scopes.

Why this matters:

- some MCP clients and connector flows expect OAuth discovery to succeed before or during tool-calling setup
- a missing discovery document can make the server look unresponsive even when `/mcp`, `/authorize`, and `/token` are otherwise reachable

Tunnel and origin notes:

- prefer a tunnel origin of `127.0.0.1:18000`, not `localhost:18000`
- this avoids IPv6 `::1` resolution mismatches where the tunnel reaches `localhost` over IPv6 but the MCP server is only listening on `127.0.0.1`
- if Cloudflare logs show connection failures to `dial tcp [::1]:18000`, treat that as an origin-binding problem, not a tool-handler failure
- force `cloudflared` to use `--protocol http2` for this connector deployment; automatic negotiation can select QUIC, and observed QUIC/IPv6 edge timeouts caused brief connector `UNAVAILABLE` failures even while the local MCP server stayed healthy

### Concurrent access today

The launcher now defaults to true stateless Streamable HTTP:

- `FASTMCP_STATELESS_HTTP=true`

This avoids making connector reliability depend on one long-lived HTTP/SSE transport session when `/mcp` is reached through a reverse proxy or tunnel. Each request gets a fresh FastMCP transport, while logical chat identity is kept separately.

When ChatGPT supplies `X-OpenAI-Session`, that stable connector session is the request-local identity and survives a regenerated `Mcp-Session-Id` after reconnects. If the connector header is absent, `Mcp-Session-Id` remains the fallback. OAuth token-to-session mappings are fallback-only because one ChatGPT OAuth credential may be reused by several logical sessions.

OAuth state mutations and persistence are serialized. The launcher also defaults `OAUTH_STATE_MAX_TOKENS=0`; if a positive soft cap is configured, valid credentials are retained. Expired access-token records remain persisted while their linked refresh token is valid so restart-time refresh and MCP resource propagation continue to work; pairs without a live refresh token are removed. A new chat must not revoke another live connector merely because its token lacks a custom chat-session binding.

If a deployment specifically requires stateful Streamable HTTP, set:

- `FASTMCP_STATELESS_HTTP=false`

However, the interactive server runtime is still shared process-wide.

`server_app.py` creates one shared:

- `ServerContext`
- `Desktop`
- `WatchDog`
- `RepositoryAutoIndexer`

`server_runtime.py` adds some protection for shared mutating operations:

- `_config_lock` serializes repo config updates
- `_index_lock` serializes indexing runs

The integrated launcher also disables the Windows UIA watchdog thread by default:

- `WINDOWS_MCP_WATCHDOG_ENABLED=false`

That watchdog is only needed for live desktop focus monitoring, and disabling it avoids the `comtypes` event-pump crash path that was taking down the whole combined server during otherwise non-desktop repo work.

Practical consequences:

- multiple chat sessions can access the same MCP server concurrently
- read-heavy search workflows are the safest for concurrent use
- desktop automation, clipboard, active-window interactions, process operations, shell commands, and VS Code editing still operate on shared machine state and can interfere across chats
- this is concurrent access, not per-chat runtime isolation

### Multi-chat edit behavior today

The VS Code bridge already has one useful isolation primitive: `session_id`.

Context reads, diagnostics, open-file requests, and edit requests are all scoped to one bridge session, so separate chats can keep separate editor context snapshots as long as they use different session ids.

However, `session_id` is not a file lock.

Two chats can still edit the same on-disk file if their sessions point at the same workspace copy. The current safety model is optimistic concurrency based on fresh reads plus `expected_text` or `expectedText`.

Practical rules for multi-chat editing today:

- use a distinct `session_id` per chat when possible
- batch related changes into one `request_vscode_workspace_edit` call instead of many sequential edits
- re-read the exact range before each follow-up edit after any failed, delayed, or cross-chat operation
- do not assume window focus, clipboard state, or desktop automation are isolated just because VS Code session context is separated

### Per-chat isolation guidance
Use the most stable authenticated request identity available. For ChatGPT connector traffic, prefer `X-OpenAI-Session`; it identifies the logical connector session even if FastMCP or the tunnel creates a new transport session after a reconnect. When that header is absent, use `Mcp-Session-Id` as the request-local fallback.

Do not use a bearer token as a one-to-one chat identity. ChatGPT can reuse one OAuth credential across several logical or transport sessions, so the persisted token-to-session association is deliberately fallback-only and is never allowed to overwrite an explicit connector/request session.

For other connectors, derive a stable fallback identity from an authenticated subject, token claims, an explicit connector session header, or a signed session token.

This protects connector/auth state across concurrent chats. It does not make Windows desktop, clipboard, shell/process state, or other machine-global interactive resources independent per chat; those still require a per-session runtime if stronger isolation is needed.

Recommended architecture:

1. Keep search and indexing as shared infrastructure.
   - GitNexus graph indexes
   - repo manifests
   - lexical and GitNexus graph search
   - repo add/remove/index operations guarded by locks
2. Move interactive runtime state behind a per-chat or per-session runtime.
   - desktop automation
   - clipboard
   - shell/process/window tools
   - DOM-active browser scraping
   - VS Code edit context
3. Resolve the runtime from a stable authenticated session key on each request instead of storing one global interactive context for all callers.
4. Add TTL cleanup for idle per-session runtimes.

### Isolation options

#### Option 1: one server worker per chat

Best isolation and simplest reasoning model.

Each chat gets its own worker process with its own runtime objects. This is the cleanest option if the system will be used by multiple chats concurrently for interactive tools.

#### Option 2: one shared HTTP server with a per-session runtime registry

Lower overhead, but requires more refactoring.

Conceptually:

```python
contexts: dict[str, SessionRuntime]

async def get_runtime(session_key: str) -> SessionRuntime:
    runtime = contexts.get(session_key)
    if runtime is None:
        runtime = SessionRuntime(session_key)
        contexts[session_key] = runtime
    return runtime
```

Tool handlers should resolve runtime state from the current request identity instead of reading from one shared global `ServerContext.desktop` or similar singleton fields.

#### Option 3: mixed model

Use one shared server for read-only search tools and separate per-session workers only for interactive tools.

This is usually the best tradeoff for this repository.

### Recommended next refactor in this repo

If refactoring incrementally, prefer this order:

1. keep the existing shared search/indexing backend
2. introduce a `SessionRuntimeManager` for interactive tools
3. derive a stable session key from OAuth or connector-provided identity
4. route interactive tools through session-scoped runtimes
5. keep repo and search tools shared unless stronger isolation is needed later

This avoids relying on transport connection state while making the most conflict-prone tools safe for concurrent multi-chat use.

### Recommended edit contract for multiple chats

Until interactive runtimes become session-scoped, document the edit contract as:

- search first to locate the right file or symbol
- use the current VS Code session, context, and diagnostics when available
- read exact numbered lines immediately before the change
- apply the smallest safe edit
- include `expected_text` or `expectedText` by default
- batch related edits from a single fresh snapshot
- re-read the file after each successful write before issuing another edit

That contract does not eliminate conflicts, but it makes multi-chat edits predictable, reviewable, and recoverable.










