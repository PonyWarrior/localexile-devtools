# Remove a worktree safely: stop its stack, unlink EVERY junction/symlink inside it FIRST (Client, Mods\..., data\clients\...,
# Tools\ooz\node_modules),
# then remove the worktree. A plain `git worktree remove` or Remove-Item -Recurse can delete through a junction, i.e.
# delete the game client it points at.
#   remove.ps1 -Path <worktree> [-DeleteBranch] [-Force]
# Refuses (unless -Force) while the worktree's Client is an agent client someone holds a client-lock.ps1 lock on, or
# while anything runs from the worktree (its live.ps1 -Stop would stop another agent's robot).
# The branch is kept unless -DeleteBranch. Python must be on PATH (or set $env:PYTHON) to read the settings.
param([Parameter(Mandatory)][string]$Path, [switch]$DeleteBranch, [switch]$Force)
$ErrorActionPreference = 'Stop'
if (-not (Test-Path $Path)) { throw "$Path not found" }
$wt = (Resolve-Path $Path).Path.TrimEnd('\')
$common = "$(git -C $wt rev-parse --path-format=absolute --git-common-dir)".Trim()
if ($LASTEXITCODE -or -not $common) { throw "$wt is not a git worktree" }
$main = Split-Path $common   # the main checkout owns <main>\.git
if ([IO.Path]::GetFullPath($main).TrimEnd('\') -eq $wt) { throw "$wt is the main checkout, not a worktree; refusing" }

if (-not $Force) {
    $py = if ($env:PYTHON) { $env:PYTHON } else { 'python' }
    $json = & $py (Join-Path $PSScriptRoot '..\devtools_config.py') --json | Out-String
    if ($LASTEXITCODE) { throw "could not read the settings (devtools_config.py --json)" }
    $cfg = $json | ConvertFrom-Json
    $client = Get-Item (Join-Path $wt 'Client') -Force -ErrorAction SilentlyContinue
    if ($client.LinkType) {
        $target = [IO.Path]::GetFullPath("$($client.Target)").TrimEnd('\')
        foreach ($p in $cfg.clients.agents.PSObject.Properties) {
            if (-not $p.Value -or [IO.Path]::GetFullPath($p.Value).TrimEnd('\') -ne $target) { continue }
            $owner = Join-Path $cfg.clients.lock_dir "client-$($p.Name).lock\owner.txt"
            if (Test-Path $owner) { throw "$wt\Client is agent client $($p.Name), locked by '$("$(Get-Content $owner -TotalCount 1)".Trim())'; refusing (-Force to override)" }
        }
    }
    $root = $wt + '\'
    $running = @(Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and
        ("$($_.ExecutablePath)".StartsWith($root, 'OrdinalIgnoreCase') -or "$($_.CommandLine)".IndexOf($root, [StringComparison]::OrdinalIgnoreCase) -ge 0) })
    if ($running) { throw "running from ${wt}: $(($running | % { "$($_.Name) $($_.ProcessId)" }) -join ', '); refusing (-Force to override)" }
}
$branch = "$(git -C $wt branch --show-current)".Trim()  # empty when detached
if (git -C $wt status --porcelain) { throw "$wt has uncommitted changes; commit or discard them first" }

if (Test-Path (Join-Path $wt 'data\stack.json')) {  # only a checkout that ran its stack has one to stop
    Push-Location $wt; try { & .\scripts\dev\live.ps1 -Agent -Stop } finally { Pop-Location }
}

# Walk the tree without entering links; collect every reparse point.
function Get-Links([IO.DirectoryInfo]$dir) {
    foreach ($e in $dir.EnumerateFileSystemInfos()) {
        if ($e.Attributes -band [IO.FileAttributes]::ReparsePoint) { $e }
        elseif ($e -is [IO.DirectoryInfo]) { Get-Links $e }
    }
}
foreach ($l in @(Get-Links ([IO.DirectoryInfo]$wt))) {
    # rmdir / del on a link remove only the link, never what it points at
    if ($l -is [IO.DirectoryInfo]) { cmd /c rmdir "$($l.FullName)" | Out-Null } else { cmd /c del /q "$($l.FullName)" | Out-Null }
    if (Test-Path -LiteralPath $l.FullName) { throw "$($l.FullName) is a link that could not be removed; not removing the worktree" }
}
if (@(Get-Links ([IO.DirectoryInfo]$wt)).Count) { throw "links remain in $wt; not removing the worktree" }

# Just-stopped servers hold their files for a few seconds; retry until the folder is gone.
git -C $main worktree remove --force $wt 2>$null
for ($i = 0; (Test-Path $wt) -and $i -lt 10; $i++) { Start-Sleep 3; Remove-Item -Recurse -Force $wt -ErrorAction SilentlyContinue }
if (Test-Path $wt) { throw "$wt is still locked; close what uses it and rerun" }
git -C $main worktree prune
if ($DeleteBranch -and $branch) { git -C $main branch -D $branch }
"removed $wt (branch $(if ($branch) { $branch } else { '(detached)' }) $(if ($DeleteBranch -and $branch) { 'deleted' } else { 'kept' }))"
