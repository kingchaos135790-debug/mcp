# MCP Workspace Notes

This workspace contains the root launcher scripts and local checkouts used to run the Windows MCP stack.

## PowerShell 5.1 Compatibility

The root launcher scripts in this folder target `powershell.exe` from Windows PowerShell 5.1, not PowerShell 7+.

Treat this as a PowerShell 5.1 versus PowerShell 7 API and behavior mismatch whenever you edit launcher code.

When editing the root launcher `.bat` files, keep these rules:

- Do not assume PowerShell 7 native-command behavior or newer APIs.
- Do not invoke a local executable by bare name from inside PowerShell. Resolve it to an absolute path first, for example `%~dp0cloudflare.exe`.
- When a native command is piped through `Tee-Object`, convert `ErrorRecord` objects back to plain text first. Without that step, PowerShell 5.1 can print normal stderr lines as `NativeCommandError` output.
- Preserve and return `$LASTEXITCODE` explicitly after the pipeline.

## Log Files

Root launcher logs are stored under `E:\Program Files\mcp\logs`.

- Each launcher run writes timestamped log files instead of reusing a single root-level `.log` file.
- Each log filename prefix is derived from the current launcher filename via `%~n0`, so renaming a root `.bat` changes future log names automatically.
- The retention count is controlled by `MCP_LOG_KEEP_COUNT`.
- If `MCP_LOG_KEEP_COUNT` is unset, the launcher uses its built-in fallback default.
- Multi-log launchers write matching launcher, stdio, and runtime logs for the same run timestamp.

Why this matters:

- PowerShell 5.1 does not behave like newer shells for native stderr handling.
- Invoking `tool.exe` by bare name from an embedded PowerShell command can fail even when the executable sits next to the `.bat` file.

Safe pattern for root launchers:

```bat
set "TOOL_EXE=%~dp0tool.exe"
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ErrorActionPreference='Continue'; & '%TOOL_EXE%' ... 2>&1 | ForEach-Object { if ($_ -is [System.Management.Automation.ErrorRecord]) { $_.Exception.Message } else { $_ } } | Tee-Object -FilePath '%LOG_PATH%' -Append; $exitCode=$LASTEXITCODE; exit $exitCode"
```

Use the same approach for Python launchers by replacing `'%TOOL_EXE%'` with the full Python executable path.

## Shared path configuration

Both root launchers read their shared paths from `mcp.paths.env`. Create it with
`Copy-Item .\mcp.paths.env.example .\mcp.paths.env`, then set `INDEX_ROOT` there.
The local config is ignored by Git, so the server and repository manager always
use the same index location. Keep the index directory outside watched repositories.

## Optional MCP keepalive

`mcp_keepalive.ps1` monitors the gateway, its configured local node, and the Cloudflare
tunnel **while the gateway launcher terminal is open**. When that launcher closes,
the watchdog exits rather than bringing the gateway back. It is deliberately
**non-destructive**: it never terminates an existing
service after an HTTP failure. If a listener or a matching tunnel already exists,
it logs the failure for investigation rather than risking downtime or duplicates.

A missing node or tunnel may be launched only after checking the exact server script,
TCP port, configured tunnel name, existing launcher processes, and a five-minute
post-launch cooldown. One named mutex permits only one watchdog instance.
If Windows process or socket inspection fails, no recovery launch occurs.
The local node is read from `windows-code-search-mcp/devices.json` and launched
through `launch_local_node.bat` with the shared paths in `mcp.paths.env`.

The desktop `launch mcp.bat` starts the gateway, tunnel, and watchdog together.
The watchdog stops automatically when the gateway terminal closes. When launching
the gateway without the desktop batch file, start the watchdog after the launcher:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\mcp_keepalive.ps1
```

Logs are written to `logs/mcp-keepalive.log`. Repeated failures include the
HTTP status or transport error category, probe latency, consecutive failure count,
listening addresses/owner PIDs, and matching server PIDs; recoveries record duration.
These diagnostics exclude URLs, raw error messages, headers, and response bodies.
The gateway probes `GET /`: an HTTP 404 still means HTTP is reachable, **not**
that MCP tool calls are functional. Compare timestamps with `logs/cloudflare-*.log`
(Cloudflare uses UTC; keepalive uses local time).
Run offline safety tests with `Invoke-Pester .\tests\mcp_keepalive.Tests.ps1`
(PowerShell 5.1, Pester 3.4+).
To apply edits to an already-running watchdog, restart only the watchdog process,
not the MCP server or Cloudflare tunnel. Closing the gateway launcher also stops
the watchdog within one monitoring cycle; to resume monitoring, start it again
after opening a new gateway launcher terminal. A permanently hung service still
needs manual intervention; this watchdog will not kill a running process.

## Local secrets

Do not put OAuth client secrets directly in tracked launcher scripts.


### Gateway memory trial

Create machine-local `windows-code-search-mcp/index-memory-policy.json` (beside
the active managed repository configuration). Example for a constrained gateway:

```json
{"pause_automatic": true, "minimum_available_mib": 4096, "minimum_commit_headroom_mib": 4096}
```

Restart only the supervised node to pause/resume its watchers and startup indexing.
All node-mediated index requests check the memory thresholds before launching the
engine; deferred requests leave existing indexes intact. Search and edits remain
available, but paused indexes can become stale. Reindex after resuming when safe.
Direct Node CLI invocations bypass this guard. No policy file means existing behavior.

Schedule `diagnostics/sample_gateway_memory_hidden.vbs` with Windows Script Host
(`wscript.exe //B //NoLogo`) once per minute for a bounded trial. The wrapper
runs the PowerShell sampler hidden and propagates its exit code. It records process/commit/pool statistics under `logs/memory-monitor`
and full pool snapshots every five minutes under `logs/pool-snapshots`.
Index start, completion, failure and deferral events are recorded separately.
Compare same-boot samples during distinct activity phases; do not infer causation
from aggregate pool counters alone.
