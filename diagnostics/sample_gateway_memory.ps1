# One bounded sample per invocation; schedule every minute for a limited trial.
param([switch]$ForcePool)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$folder = Join-Path $root 'logs\memory-monitor'
New-Item -ItemType Directory -Path $folder -Force | Out-Null
$now = Get-Date
$utc = $now.ToUniversalTime()
$memory = Get-CimInstance Win32_PerfFormattedData_PerfOS_Memory
$os = Get-CimInstance Win32_OperatingSystem
$processes = @(Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='node.exe' OR Name='rg.exe' OR Name='cloudflare.exe' OR Name='ssh.exe'")
$selected = @{}
$prefix = $root.TrimEnd('\') + '\'
foreach ($process in $processes) {
    if (($process.ExecutablePath -and $process.ExecutablePath.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) -or
        ($process.CommandLine -and $process.CommandLine.IndexOf($prefix, [StringComparison]::OrdinalIgnoreCase) -ge 0)) {
        $selected[[int]$process.ProcessId] = $true
    }
}
# Include descendants such as system-installed Node or ripgrep.
do {
    $added = $false
    foreach ($process in $processes) {
        if ($selected.ContainsKey([int]$process.ParentProcessId) -and -not $selected.ContainsKey([int]$process.ProcessId)) {
            $selected[[int]$process.ProcessId] = $true
            $added = $true
        }
    }
} while ($added)
$details = @(
    foreach ($process in $processes) {
        if (-not $selected.ContainsKey([int]$process.ProcessId)) { continue }
        $live = Get-Process -Id $process.ProcessId -ErrorAction SilentlyContinue
        if (-not $live) { continue }
        $kind = 'other'
        if ($process.CommandLine -match 'index_repository|gitnexus.*analyze') { $kind = 'index' }
        elseif ($process.CommandLine -match 'server\.py') { $kind = 'server' }
        elseif ($process.CommandLine -match 'node_supervisor') { $kind = 'supervisor' }
        elseif ($process.Name -eq 'cloudflare.exe') { $kind = 'tunnel' }
        [pscustomobject]@{
            Pid = $live.Id
            ParentPid = $process.ParentProcessId
            Name = $live.ProcessName
            Kind = $kind
            StartedAt = $process.CreationDate.ToString('o')
            WorkingMiB = [math]::Round($live.WorkingSet64 / 1MB, 2)
            PrivateMiB = [math]::Round($live.PrivateMemorySize64 / 1MB, 2)
            Handles = $live.HandleCount
        }
    }
)
$available = [long]$memory.AvailableMBytes
$headroom = [math]::Round(($memory.CommitLimit - $memory.CommittedBytes) / 1MB, 2)
$policyPath = Join-Path $root 'windows-code-search-mcp\index-memory-policy.json'
$policy = $null
if (Test-Path -LiteralPath $policyPath) {
    try { $policy = Get-Content -LiteralPath $policyPath -Raw | ConvertFrom-Json }
    catch { $policy = 'invalid' }
}
$row = [pscustomobject]@{
    RecordedAt = $now.ToString('o')
    BootAt = $os.LastBootUpTime.ToString('o')
    AvailableMiB = $available
    TotalMiB = [math]::Round($os.TotalVisibleMemorySize / 1024, 2)
    CommittedMiB = [math]::Round($memory.CommittedBytes / 1MB, 2)
    CommitLimitMiB = [math]::Round($memory.CommitLimit / 1MB, 2)
    CommitHeadroomMiB = $headroom
    PagedPoolMiB = [math]::Round($memory.PoolPagedBytes / 1MB, 2)
    NonpagedPoolMiB = [math]::Round($memory.PoolNonpagedBytes / 1MB, 2)
    PagesInputPerSec = $memory.PagesInputPersec
    PagesOutputPerSec = $memory.PagesOutputPersec
    McpWorkingMiB = [math]::Round(($details | Measure-Object WorkingMiB -Sum).Sum, 2)
    McpPrivateMiB = [math]::Round(($details | Measure-Object PrivateMiB -Sum).Sum, 2)
    IndexProcesses = @($details | Where-Object Kind -eq 'index').Count
    Critical = ($available -lt 2048 -or $headroom -lt 2048)
    Policy = $policy
    Processes = $details
}
$target = Join-Path $folder ("samples-{0:yyyyMMdd}.jsonl" -f $utc)
if ((Test-Path -LiteralPath $target) -and (Get-Item -LiteralPath $target).Length -ge 32MB) {
    throw "Daily memory sample log limit reached: $target"
}
$row | ConvertTo-Json -Depth 6 -Compress | Add-Content -LiteralPath $target -Encoding UTF8
# Preserve the existing full kernel tag/process snapshot format, every fifth minute.
if ($ForcePool -or $now.Minute % 5 -eq 0) {
    try { & (Join-Path $PSScriptRoot 'capture_pool_tags.ps1') -Top 5 | Out-Null }
    catch {
        ("{0} Pool capture failed: {1}" -f $now.ToString('o'), $_.Exception.Message) |
            Add-Content -LiteralPath (Join-Path $folder 'sampler-errors.log') -Encoding UTF8
        throw
    }
}
$row | Select-Object RecordedAt, AvailableMiB, CommitHeadroomMiB, PagedPoolMiB, NonpagedPoolMiB, McpWorkingMiB, IndexProcesses, Critical | Format-List
