# Create one worktree per issue for an agent: <root>\<issue>-<slug> on branch <prefix>/<issue>-<slug>, from the
# latest origin/main of [core] checkout. <root> defaults to <checkout>-worktrees next to the checkout.
#   new.ps1 -Issue 123 -Slug crash-on-login [-Prefix fix] [-Root <dir>]
# Client\ is NOT linked or copied here: get an agent client with robot/client-lock.ps1 take -Checkout <wt> (multi-client
# mode), or link your client yourself (mklink /J) and remove the worktree only with worktree/remove.ps1.
# Mods\ is copied, not linked (each worktree builds its own mod binaries); data\ and Config\ are copied, so this
# checkout's servers never write the main checkout's databases. Start its stack with live.ps1 -Agent (own ports).
# Python must be on PATH (or set $env:PYTHON) to read the settings.
param([Parameter(Mandatory)][int]$Issue, [Parameter(Mandatory)][string]$Slug, [string]$Prefix = 'fix', [string]$Root = '')
$ErrorActionPreference = 'Stop'
$py = if ($env:PYTHON) { $env:PYTHON } else { 'python' }
$json = & $py (Join-Path $PSScriptRoot '..\devtools_config.py') --json | Out-String
if ($LASTEXITCODE) { throw "could not read the settings (devtools_config.py --json)" }
$main = ($json | ConvertFrom-Json).core.checkout
if (-not $main) { throw "[core] checkout is not set in devtools.toml" }
if (-not $Root) { $Root = Join-Path (Split-Path $main) "$(Split-Path $main -Leaf)-worktrees" }
$name = "$Issue-$Slug"; $branch = "$Prefix/$name"
$wt = Join-Path $Root $name
if (Test-Path $wt) { throw "$wt already exists" }

git -C $main fetch --quiet origin
if ($LASTEXITCODE) { throw 'git fetch origin failed' }
git -C $main worktree add -b $branch $wt origin/main
if ($LASTEXITCODE) { throw 'git worktree add failed' }
git -C $wt branch --unset-upstream 2>$null  # push target (your fork) is set on first push

# /XJ: never follow junctions inside Mods (a link to a client would copy the whole client)
if (Test-Path (Join-Path $main 'Mods')) {
    robocopy (Join-Path $main 'Mods') (Join-Path $wt 'Mods') /E /XJ /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "copying Mods failed ($LASTEXITCODE)" }
}
# data\: everything but per-checkout state (port block, client sessions, walk maps) and tracked files (schema\)
$skip = 'clients', 'stack.json', 'walkability', 'schema'
if (Test-Path (Join-Path $main 'data')) {
    New-Item -ItemType Directory -Force (Join-Path $wt 'data') | Out-Null
    Get-ChildItem (Join-Path $main 'data') | Where-Object { $skip -notcontains $_.Name -and -not $_.LinkType } |
        Copy-Item -Destination (Join-Path $wt 'data') -Recurse -Force
}
if (Test-Path (Join-Path $main 'Config')) {   # contents into Config\ (Config may already exist if partly tracked)
    New-Item -ItemType Directory -Force (Join-Path $wt 'Config') | Out-Null
    Copy-Item (Join-Path $main 'Config\*') (Join-Path $wt 'Config') -Recurse -Force
}
# Tools\ooz\node_modules is untracked, but level generation and extract-data.ps1 need ooz-wasm from it: link the main
# checkout's install (run `npm install` in its Tools\ooz once). The install is shared: `npm install` inside a worktree
# changes it for the main checkout and every worktree. remove.ps1 unlinks it before removing the worktree.
$ooz = Join-Path $main 'Tools\ooz\node_modules'
if ((Test-Path (Join-Path $wt 'Tools\ooz')) -and (Test-Path $ooz)) {
    New-Item -ItemType Junction -Path (Join-Path $wt 'Tools\ooz\node_modules') -Target $ooz | Out-Null
} elseif (Test-Path (Join-Path $wt 'Tools\ooz')) {
    Write-Warning "$ooz missing (run npm install in $main\Tools\ooz), so the worktree has no ooz-wasm"
}

"worktree $wt on $branch"
"start its stack: cd '$wt'; .\scripts\dev\live.ps1 -Agent   (own ports; stop with -Agent -Stop)"
"remove it with: powershell -File worktree/remove.ps1 -Path '$wt'   (never a plain git worktree remove)"
