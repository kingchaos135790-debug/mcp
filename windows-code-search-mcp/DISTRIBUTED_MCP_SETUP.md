# Distributed MCP setup

Keep the existing standalone launcher for single-machine use. The new launchers live
beside `server.py`; neither changes the root launcher's settings or existing OAuth state.

## Install each full Windows node

Copy this repository layout to the device, preserving the sibling `Windows-MCP`,
`windows-code-search-mcp` and `ripgrep-treesitter-qdrant-mcp` directories. Use Python 3.13+
and the existing Windows-MCP environment/dependency installation procedure. This release
is validated against FastMCP 3.0.1. Build the search core using `npm ci` and `npm run build`
in its directory; Node.js, ripgrep, GitNexus and native tree-sitter dependencies are required.

Install Windows OpenSSH Server on each remote node and configure key authentication for
the gateway account. Verify the server host key independently and add it to the gateway
account's known_hosts. Confirm `ssh -o BatchMode=yes user@hostname hostname` succeeds
without prompts. SSH setup is intentionally manual; the launcher never accepts unknown
host keys, provisions keys, changes firewall rules or installs services.

From a PowerShell console in `windows-code-search-mcp` on the laptop:

```powershell
$env:INDEX_ROOT = 'C:\mcp-index-data'
$env:AUTO_INDEX_CONFIG_PATH = 'C:\mcp-config\managed-repositories.json'
.\launch_node.bat -DeviceId laptop -Port 18000 -CheckOnly
.\launch_node.bat -DeviceId laptop -Port 18000
```

Use `main_desktop` as the other node's ID. IDs must match the gateway registry exactly.
The node listener is always loopback; binding to a LAN address is rejected. Node role
ignores inherited public OAuth settings. Without an explicit index path the launcher uses
`%LOCALAPPDATA%\windows-code-search-mcp\indexes`. Configure managed repositories normally
on each node; paths and indexes belong to that device. The desktop tools require the
appropriate logged-in interactive Windows session. An SSH tunnel does not start the node.

For optional SSH server installation checks:

```powershell
$env:MCP_DEVICE_ID = 'laptop'
& '..\Windows-MCP\.venv\Scripts\python.exe' -m distributed.preflight --role node --require-ssh
```

Preflight checks Python, Windows dependencies, Node.js, search build, GitNexus, tree-sitter,
ripgrep and index-root writability. It checks availability, not a full repository reindex
or whether sshd is running and accessible from the gateway.

## Configure the gateway

The gateway can use the existing Python environment, or a separate environment with
`requirements-gateway.txt` installed. Keep the sibling Windows-MCP source for its OAuth
provider; Windows desktop dependencies, Node.js and indexes are not used by the gateway.
Set `PYTHON_EXE` or pass `-PythonExe` when using a different environment.

Copy `devices.example.json` to `devices.json` and replace the example host addresses and
SSH usernames. Machine-specific `devices.json` is ignored by Git. Each device may use
`"transport": "ssh"` (the default) or `"transport": "local"`.

For `ssh`, `local_forward_port` is the gateway-side SSH forward and `remote_mcp_port` is the
node's loopback listener. Do not run manual tunnels on the same forwarded ports while the
gateway's supervisors own them. Use `ssh_port` for nondefault SSH ports and the gateway
account's SSH config/agent for IdentityFile/key selection.

For `local`, the node is already on the gateway machine: set `host` to `127.0.0.1`, set
`ssh_user` to a harmless local label such as `local`, and set `local_forward_port` equal to
`remote_mcp_port`. No SSH process is created. The gateway requires exactly one enabled local
node; it is the default host for direct tools when `device_id` is omitted. The gateway HTTP
port must differ from every node/forwarded port.

Do not place passwords, private keys or OAuth secrets in the device registry. Optional `allowed_tools` accepts an exact list such as:

```json
"allowed_tools": ["hybrid_code_search", "get_file_range", "list_indexed_repositories"]
```

Omitting it permits all node tools. An empty list permits none. This restricts tools,
not filesystem paths or the authority of a permitted PowerShell tool.

For a restricted device, include the toolset entry points and each permitted member by exact qualified name. This example allows only the FL Studio connection check.

```json
"allowed_tools": ["get_toolset", "call_toolset_tool", "fl_studio.fl_connection_status"]
```

The gateway filters discovery and checks calls against the target device's list. Granting the entry points alone grants no members.

Set the existing OAuth environment variables for the public gateway, then launch:

```powershell
$env:OAUTH_ENABLED = 'true'
$env:OAUTH_BASE_URL = 'https://your-existing-mcp-domain.example'
# Supply your existing OAUTH_CLIENT_ID, OAUTH_CLIENT_SECRET and redirect/scope settings.
.\launch_gateway.bat -DevicesPath '.\devices.json' -Port 18000 -CheckOnly
.\launch_gateway.bat -DevicesPath '.\devices.json' -Port 18000
```

Point the public reverse tunnel at the gateway only. Do not run the existing standalone
server on the same port. Gateway OAuth uses the existing persistent provider; the default
OAuth state path is unchanged so switching roles can preserve credentials. For concurrent
independent gateways, assign separate `OAUTH_STATE_PATH` values.

An unauthenticated local test requires both `OAUTH_ENABLED=false` and
`MCP_GATEWAY_ALLOW_NO_AUTH=true`. This override works only for loopback listeners and
must not be used with a public reverse tunnel. For example:

```powershell
$env:OAUTH_ENABLED = 'false'
$env:MCP_GATEWAY_ALLOW_NO_AUTH = 'true'
.\launch_gateway.bat -DevicesPath '.\devices.json' -Port 19000
```

The role can also be selected directly with `MCP_ROLE` when running `server.py`. Node and
gateway roles select Streamable HTTP automatically. Source/search paths derive from the
installation directory; existing `WINDOWS_MCP_DIR`, `SEARCH_ENGINE_DIR`, `NODE_EXE` and
`AUTO_INDEX_CONFIG_PATH` overrides remain available.

The gateway persists each node's last verified identity and MCP tool schemas in
`node-schema-cache.json` next to `devices.json` by default. Cached host schemas are restored
before network health checks, so the routed tool surface stays stable across gateway restarts.
The cache stores the complete verified schema. The gateway applies the current device allowlist on load.
Older filtered caches need one successful online refresh after upgrade.
Periodic monitoring uses the node's private `/__node_health` route and does not call
`list_tools`; schema discovery runs only when the node's `tool_contract` hash changes, when no
verified cache exists, or when an explicit schema refresh is requested. Set
`MCP_NODE_SCHEMA_CACHE_PATH` to override the cache location.

## Operation and limits

The gateway exposes `list_devices`, `device_health` and `distributed_code_search`, plus one
copy of each direct host-node tool such as `PowerShell`, `hybrid_code_search` and
`get_file_range`. Direct tools include an optional `device_id`: omit it to use the local host
node, or set it explicitly to run the same tool on another configured PC. Device IDs are not
expanded into duplicate tool names.

```json
{
  "query": "configuration loader",
  "device_ids": ["laptop", "main_desktop"],
  "limit": 8
}
```

For a particular repository, add `"repo": {"deviceId": "laptop", "repoId": "actual-repo-id"}`.
Get the remote repository ID by calling `list_indexed_repositories` with
`{"device_id": "laptop"}`. Repository names and paths can overlap across devices. Original
scores and backend warnings are preserved; merge order interleaves node rankings rather than
comparing scores from unrelated indexes.

| Setting | Default | Meaning |
| --- | --- | --- |
| `MCP_DEVICES_PATH` | adjacent `devices.json` | Gateway registry |
| `MCP_NODE_SCHEMA_CACHE_PATH` | adjacent `node-schema-cache.json` | Persisted last-verified node identity/tool schemas |
| `MCP_GATEWAY_MAX_RESULT_CHARS` | `24000` | Proxied tool-result character budget before schema-preserving truncation |
| `MCP_SSH_EXE` | resolved system ssh | Absolute OpenSSH executable override |
| `MCP_HEALTH_INTERVAL_SECONDS` | 15 | Background refresh interval per node |
| `MCP_HEALTH_TIMEOUT_SECONDS` | 5 | Identity/schema refresh deadline |
| `MCP_NODE_CALL_TIMEOUT_SECONDS` | 600 | Overall routed node call deadline |
| `MCP_DISTRIBUTED_SEARCH_TIMEOUT_SECONDS` | 60 | Per-active-node aggregate search deadline |
| `MCP_LOG_KEEP_COUNT` | 3 | Launcher log retention per role/type |

Remote-node outages do not change the public direct-tool list because the local host schema is
canonical. Persisted verified host schemas stay visible across gateway restarts, and calls
recover after a node returns. If the host has never connected, direct tools remain unknown until
its first successful health/schema check. Contract-hash changes trigger schema refresh
automatically. Restart the gateway after registry/policy changes.

The gateway never retries a tool call automatically. A timeout or dropped connection can
occur after an edit/shell operation succeeded; inspect the remote outcome before retrying.
Aggregate searches return partial results and per-device errors. Cancelling a request stops
waiting but may not terminate a search subprocess already running on the node.
Upgrade both gateway and node for per-call PowerShell and toolset cancellation. Cancelling a queued FL
command prevents dispatch. Commands already sent to FL Studio can still take effect.
The gateway flags clipped results in `_meta["windows-mcp/truncated"]`. Oversized Piano roll pages
return an error so the caller can retry with a smaller page.

Chat identity is forwarded across the private hop; gateway OAuth tokens, cookies and gateway
transport IDs are not. Desktop, clipboard and shell state remain shared within each machine.
The loopback boundary trusts local processes and the SSH account. This is not tenant isolation.

The launchers use Windows PowerShell 5.1-compatible APIs and absolute executable paths.
Logs go under the repository's root `logs` directory with per-run timestamps and role-specific
prefixes. Preflight failures and server exits return their actual exit status. Stop the
gateway normally to let its supervisors terminate their SSH child processes.

## Verification

Run the new tests from `windows-code-search-mcp`:

```powershell
& '..\Windows-MCP\.venv\Scripts\python.exe' -m unittest discover -s distributed/tests -v
```

Legacy tests in `tests` should be run one file per interpreter because they install global
package stubs. The new integration suite starts actual loopback HTTP MCP test servers, with
synthetic tool implementations and a fake tunnel supervisor; it does not provision live SSH.

Before connecting the public gateway, check both physical nodes:

1. `list_devices` reports the expected IDs; `device_health` with no arguments checks the local host.
2. Search the host through `hybrid_code_search` with no `device_id`, then search a remote node with `device_id` set.
3. Read a returned host file through `get_file_range`; for a remote result, pass that node's `device_id`.
4. Run `PowerShell` with `hostname` once without `device_id` and once with the remote device ID; compare the machines.
5. Stop/restart one node; the other remains usable, and the restarted node recovers.
6. Run aggregate search during an outage and confirm results identify the reachable device.

If SSH fails, check the known host key, key authentication, username, sshd availability and
local port ownership. An identity mismatch means the configured ID does not match
`MCP_DEVICE_ID`, or the forward points at the wrong node. Fix it rather than bypassing the check.

## Automatic node recovery

Node launchers now supervise the private HTTP server in a separate process. Every 15
seconds the supervisor probes the loopback identity endpoint (5-second timeout).
Three consecutive failed probes restart only the owned node process tree; the gateway
and its SSH tunnel stay running. Before the first successful probe, each child gets a
90-second startup grace period. Repeated startup failures exit after three attempts;
the existing scheduled-task restart policy can then apply. A 5-second delay separates
restarts. In-flight requests can be interrupted; the gateway does not replay them.

Windows job objects contain each child and its descendants; stopping the launcher
also closes the job, so a child cannot remain behind as an orphan. The supervisor
refuses to start if another listener already owns the port. Gateway keepalive recognizes
the local supervisor and does not compete with it.

The launcher retains timestamped `*-watchdog-*.log` (probe failures, restart reason,
process accounting) and `*-trace-*.log` (thread stacks if the event loop stalls for
25 seconds). These are independent of the child stdout pipeline. No HTTP response
bodies or credentials are included in watchdog probe logs. Set
`MCP_NODE_WATCHDOG_ENABLED=false` to disable supervision for debugging, or override
`MCP_NODE_WATCHDOG_INTERVAL_SECONDS`, `MCP_NODE_WATCHDOG_TIMEOUT_SECONDS`,
`MCP_NODE_WATCHDOG_FAILURES`, `MCP_NODE_WATCHDOG_STARTUP_GRACE_SECONDS` and
`MCP_NODE_WATCHDOG_RESTART_DELAY_SECONDS` before launching. Stop and relaunch an
existing node once to activate the new supervisor.
