# Multi-client mode: lists agent client locks held for -Minutes or longer with no game running on that client (an
# agent that ended its turn or stalled while holding a client). Prints nothing when all is fine; run it every
# 20-30 min from whatever supervises your agents and release or ask about what it reports.
# Usage: idle-locks.ps1 [-Minutes 30]      Python must be on PATH (or set $env:PYTHON) to read the settings.
param([int]$Minutes = 30)
$ErrorActionPreference = 'Stop'
$py = if ($env:PYTHON) { $env:PYTHON } else { 'python' }
$json = & $py (Join-Path $PSScriptRoot '..\devtools_config.py') --json | Out-String
if ($LASTEXITCODE) { throw "could not read the settings (devtools_config.py --json)" }
$cfg = $json | ConvertFrom-Json
$dir = $cfg.clients.lock_dir
$clients = @{}
foreach ($p in $cfg.clients.agents.PSObject.Properties) { if ($p.Value) { $clients[$p.Name] = [IO.Path]::GetFullPath($p.Value).TrimEnd('\') } }
# a game runs from <checkout>\Client\Game.patched.exe, where Client is usually a junction to the client folder
$busy = @(Get-Process Game.patched -ErrorAction SilentlyContinue | ? Path | ForEach-Object {
    $c = Split-Path $_.Path; $i = Get-Item $c -ErrorAction SilentlyContinue
    [IO.Path]::GetFullPath($(if ($i.LinkType) { "$($i.Target)" } else { $c })).TrimEnd('\')
})
$state = Join-Path $dir 'idle-locks.state.json'   # first time each lock (client + owner) was seen idle
$seen = @{}
if (Test-Path $state) { (Get-Content $state -Raw | ConvertFrom-Json).PSObject.Properties | ForEach-Object { $seen[$_.Name] = [datetime]$_.Value } }
$now = Get-Date; $next = @{}
foreach ($k in $clients.Keys | Sort-Object) {
    $o = Join-Path $dir "client-$k.lock\owner.txt"
    if (-not (Test-Path $o)) { continue }
    $owner = "$(Get-Content $o -TotalCount 1)".Trim()
    if ($busy -contains $clients[$k]) { continue }
    $key = "$k|$owner"; $since = if ($seen[$key]) { $seen[$key] } else { $now }; $next[$key] = $since.ToString('s')
    $idle = [int]($now - $since).TotalMinutes
    if ($idle -ge $Minutes) { "client $k held by '$owner', no game running for $idle min" }
}
if (Test-Path $dir) { $next | ConvertTo-Json | Set-Content $state }
