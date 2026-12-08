# Upstream sync (meant for a schedule, needs no model). Never touches the working tree or checked-out branch:
# fast-forwards your fork's main on GitHub ([tracker] fork, optional) and the local main ref of [core] checkout, then
# flags new upstream commits that touch the same files as (or mention the issue of) a local work branch.
# Lines starting "ALERT" need attention. Assumes the core checkout's upstream remote is `origin` (the main repo).
# Branch names like <type>/<issue>-<slug> (e.g. fix/123-crash) link a branch to its issue.
# Python must be on PATH (or set $env:PYTHON) to read the settings; `gh` (logged in) for the fork sync.
$ErrorActionPreference = 'Continue'  # PS 5.1 turns native stderr into errors; check $LASTEXITCODE instead
$py = if ($env:PYTHON) { $env:PYTHON } else { 'python' }
$json = & $py (Join-Path $PSScriptRoot '..\devtools_config.py') --json | Out-String
if ($LASTEXITCODE) { throw "could not read the settings (devtools_config.py --json)" }
$cfg = $json | ConvertFrom-Json
$repo = $cfg.core.checkout
if (-not $repo) { throw "[core] checkout is not set in devtools.toml" }
$stateFile = Join-Path $PSScriptRoot 'sync-state.json'
Set-Location $repo

$out = @()
if ($cfg.tracker.fork) {
  gh repo sync $cfg.tracker.fork --source $cfg.tracker.main_repo --branch main 2>&1 | Out-Null
  if ($LASTEXITCODE) { $out += "ALERT fork sync failed (gh exit $LASTEXITCODE): fork main may have diverged" }
}
git fetch --quiet origin 2>&1 | Out-Null
if ($LASTEXITCODE) { "ALERT git fetch origin failed (exit $LASTEXITCODE): no network, or no remote named origin?"; exit 1 }
$upstream = "$(git rev-parse origin/main 2>$null)".Trim()
if (-not $upstream) { "ALERT origin/main not found in $repo (sync.ps1 expects the main repo as remote origin)"; exit 1 }

# Branch -> checkout path, for every worktree.
$checkouts = @{}; $path = $null
foreach ($l in git worktree list --porcelain) { if ($l -like 'worktree *') { $path = $l.Substring(9) } elseif ($l -like 'branch refs/heads/*') { $checkouts[$l.Substring(18)] = $path } }
if (-not $checkouts.ContainsKey('main')) { git fetch --quiet . origin/main:main 2>&1 | Out-Null }  # fast-forward only; refused if not ff

$state = if (Test-Path $stateFile) { Get-Content $stateFile -Raw | ConvertFrom-Json } else { $null }
$last = if ($state) { $state.upstream } else { $null }
$now = Get-Date
$range = if ($last -and $last -ne $upstream) { "$last..$upstream" } else { $null }
$commits = if ($range) { @(git rev-list --reverse $range) } else { @() }
$out = @("sync $(Get-Date -Format s) upstream $($upstream.Substring(0,9)) new=$($commits.Count)") + $out

if ($commits.Count) {
  $branches = @(git for-each-ref --format='%(refname:short)' refs/heads | Where-Object { $_ -ne 'main' })
  foreach ($b in $branches) {
    $base = (git merge-base $b origin/main).Trim()
    $mine = @(git diff --name-only $base $b)
    if ($checkouts.ContainsKey($b)) { $mine += @(git -C $checkouts[$b] diff --name-only HEAD) + @(git -C $checkouts[$b] ls-files --others --exclude-standard) }
    $mine = $mine | Where-Object { $_ } | Sort-Object -Unique
    $issue = if ($b -match '^\w+/(\d+)-') { $Matches[1] } else { $null }
    foreach ($c in $commits) {
      $subject = (git log -1 --format='%h %s (%an)' $c).Trim()
      $body = git log -1 --format='%B' $c | Out-String
      $files = @(git diff-tree --no-commit-id --name-only -r $c)
      $overlap = @($files | Where-Object { $mine -contains $_ })
      $why = @()
      if ($overlap.Count) { $why += "touches $($overlap -join ', ')" }
      if ($issue -and $body -match "#$issue\b") { $why += "mentions #$issue" }
      if ($why.Count) { $out += "ALERT branch $b`: upstream $subject $($why -join '; ')" }
    }
  }
}
# Re-emit alerts for an hour so a watcher on another schedule (watch.js) cannot miss one between its runs; it dedups.
$alerts = @($out | Where-Object { $_ -like 'ALERT*' } | ForEach-Object { @{ line = $_; at = $now.ToString('o') } })
if ($state -and $state.alerts) { $alerts += @($state.alerts | Where-Object { [datetime]$_.at -gt $now.AddHours(-1) -and ($out -notcontains $_.line) }) }
@{ upstream = $upstream; alerts = $alerts } | ConvertTo-Json -Depth 4 | Set-Content -Encoding utf8 $stateFile
$out = @($out | Where-Object { $_ -notlike 'ALERT*' }) + @($alerts | ForEach-Object { $_.line })
$out -join "`n"
