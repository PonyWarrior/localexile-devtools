# Optional multi-client mode ([clients] lock = true in devtools.toml): locks on separate copies of the game client,
# so several agents (or you and an agent) never drive or change the same client at once.
#   [clients] user        = the copy you play on. Agents never touch it; owners named user-* lock it for themselves.
#   [clients.agents] A, B = agent copies. Agents take whichever is free.
# Take a lock before changing a client's installed mods/files or launching any game on that client; release it when
# the game has exited and the client is back to how you found it.
#   client-lock.ps1 take -Owner "<task>" [-Checkout <dir>] [-WaitMinutes 60]
#       agents: waits for a free agent client, prints "client: <path>"; with -Checkout, points <dir>\Client at it
#       user-*: takes the user client (only queues behind another user-* owner)
#   client-lock.ps1 release -Owner "<task>"
#   client-lock.ps1 status
# A second take by the same owner reuses the client it already holds. Optional files in the lock dir:
#   client-max.txt      a number: at most that many agent clients held at once (e.g. RAM); delete it to allow all
#   client-reserve.txt  an owner name: that owner gets the next free agent client, other agents wait
#   robots-paused.flag  no agent takes at all while it exists; waiting takes do not time out meanwhile
# Every take/release is appended to client-lock.log there, to trace a lock nobody remembers taking.
# Python must be on PATH (or set $env:PYTHON) to read the settings.
param([Parameter(Mandatory)][ValidateSet('take','release','status')][string]$Action, [string]$Owner = '',
      [string]$Checkout = '', [int]$WaitMinutes = 60)
$ErrorActionPreference = 'Stop'
$py = if ($env:PYTHON) { $env:PYTHON } else { 'python' }
$json = & $py (Join-Path $PSScriptRoot '..\devtools_config.py') --json | Out-String
if ($LASTEXITCODE) { throw "could not read the settings (devtools_config.py --json)" }
$cfg = $json | ConvertFrom-Json
$dir = $cfg.clients.lock_dir
$clients = [ordered]@{}
if ($cfg.clients.user) { $clients['user'] = $cfg.clients.user }
foreach ($p in $cfg.clients.agents.PSObject.Properties) { if ($p.Value) { $clients[$p.Name] = $p.Value } }
if (-not ($clients.Keys | ? { $_ -ne 'user' })) { throw "no agent clients: list them under [clients.agents] in devtools.toml" }
New-Item -ItemType Directory -Force $dir | Out-Null
function LockOf($k) { Join-Path $dir "client-$k.lock" }
function Holder($k) { $i = Join-Path (LockOf $k) 'owner.txt'; if (Test-Path $i) { "$(Get-Content $i -TotalCount 1)".Trim() } }
function Log($m) { "$(Get-Date -Format s) pid $PID ppid $((Get-CimInstance Win32_Process -Filter "ProcessId=$PID").ParentProcessId) $m" | Add-Content (Join-Path $dir 'client-lock.log') }
function Point($checkout, $target) {
    $j = Join-Path $checkout 'Client'
    $it = Get-Item $j -Force -ErrorAction SilentlyContinue
    if ($it -and -not ($it.Attributes -match 'ReparsePoint')) { throw "$j is a real folder, not a junction; refusing" }
    if ($it -and "$($it.Target)" -eq $target) { return }
    if ($it) { cmd /c rmdir "$j" | Out-Null }   # rmdir on a junction removes only the link, never the client
    cmd /c mklink /J "$j" "$target" | Out-Null
}
switch ($Action) {
  'status' { foreach ($k in $clients.Keys) { $h = Holder $k; "{0,-5} {1}  {2}" -f $k, $clients[$k], $(if ($h) { "held by: $h" } else { 'free' }) }; exit 0 }
  'take' {
    if (-not $Owner) { throw '-Owner required' }
    if ($Owner -like 'user-*') {
      if (-not $clients.Contains('user')) { throw "user-* owners need [clients] user in devtools.toml" }
      $keys = @('user')
    } else {
      $keys = @($clients.Keys | ? { $_ -ne 'user' -and (Test-Path $clients[$_]) })
      if (-not $keys) { throw "none of the agent clients exists: $(($clients.Values) -join ', ')" }
    }
    $all = $keys; $agent = $Owner -notlike 'user-*'
    $res = Join-Path $dir 'client-reserve.txt'; $max = Join-Path $dir 'client-max.txt'
    $deadline = (Get-Date).AddMinutes($WaitMinutes); $said = $false
    while ($true) {
      # one client per owner: a second take under the same owner (a leftover or restarted take) reuses the held one
      $mine = @($clients.Keys | ? { "$(Holder $_)".StartsWith("$Owner since ") })
      if ($mine) {
        $k = $mine[0]; if ($Checkout) { Point $Checkout $clients[$k] }
        "already held by $Owner"; "client: $($clients[$k])"; exit 0
      }
      $keys = $all
      $r = if (Test-Path $res) { (Get-Content $res -Raw).Trim() } else { '' }
      if ($agent -and $r -and $r -ne $Owner) { $keys = @() }   # shortcut: one reserved owner at a time
      if ($agent -and (Test-Path (Join-Path $dir 'robots-paused.flag'))) { $keys = @(); $deadline = (Get-Date).AddMinutes($WaitMinutes) }
      if ($agent -and (Test-Path $max) -and @($clients.Keys | ? { $_ -ne 'user' -and (Holder $_) }).Count -ge [int](Get-Content $max -Raw)) { $keys = @() }
      foreach ($k in $keys) {
        try { New-Item -ItemType Directory (LockOf $k) -ErrorAction Stop | Out-Null } catch { continue }
        # Concurrent New-Item calls can both succeed. Only the exclusive creator may publish an owner.
        try { [IO.File]::Open((Join-Path (LockOf $k) 'claim'), 'CreateNew').Close() } catch [IO.IOException] { continue }
        "$Owner since $(Get-Date -Format s)" | Set-Content -Encoding utf8 (Join-Path (LockOf $k) 'owner.txt')
        if ($Checkout) {
          try { Point $Checkout $clients[$k] } catch { Remove-Item -Recurse -Force (LockOf $k); throw }  # no lock without a client
        }
        Log "take $k $Owner"
        if ($r -eq $Owner) { Remove-Item $res -ErrorAction SilentlyContinue }
        "taken by $Owner"; "client: $($clients[$k])"; exit 0
      }
      if (-not $said) { "waiting; " + (($all | % { $h = Holder $_; if ($h) { "$_ held by: $h" } else { "$_ free (client-max/reserve/paused)" } }) -join '; '); $said = $true }
      if ((Get-Date) -gt $deadline) { "timeout"; exit 1 }
      Start-Sleep $(if ($r -eq $Owner) { 2 } else { 20 })   # the reserved owner polls fast
    }
  }
  'release' {
    foreach ($k in $clients.Keys) { if ("$(Holder $k)".StartsWith("$Owner since ")) { Remove-Item -Recurse -Force (LockOf $k); Log "release $k $Owner"; "released $k"; exit 0 } }
    "not held by $Owner"; exit 1
  }
}
