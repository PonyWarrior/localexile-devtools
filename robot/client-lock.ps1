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
function LockOf($k) { Join-Path $dir "client-$k.lock" }   # a directory: New-Item fails atomically if it exists
function Holder($k) { $i = Join-Path (LockOf $k) 'owner.txt'; if (Test-Path $i) { (Get-Content $i -Raw).Trim() } }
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
    $deadline = (Get-Date).AddMinutes($WaitMinutes); $said = $false
    while ($true) {
      foreach ($k in $keys) {
        try { New-Item -ItemType Directory (LockOf $k) -ErrorAction Stop | Out-Null } catch { continue }
        "$Owner since $(Get-Date -Format s)" | Set-Content -Encoding utf8 (Join-Path (LockOf $k) 'owner.txt')
        if ($Checkout) {
          try { Point $Checkout $clients[$k] } catch { Remove-Item -Recurse -Force (LockOf $k); throw }  # no lock without a client
        }
        "taken by $Owner"; "client: $($clients[$k])"; exit 0
      }
      if (-not $said) { "waiting; " + (($keys | % { "$_ held by: $(Holder $_)" }) -join '; '); $said = $true }
      if ((Get-Date) -gt $deadline) { "timeout"; exit 1 }
      Start-Sleep 20
    }
  }
  'release' {
    foreach ($k in $clients.Keys) { if ("$(Holder $k)".StartsWith("$Owner since ")) { Remove-Item -Recurse -Force (LockOf $k); "released $k"; exit 0 } }
    "not held by $Owner"; exit 1
  }
}
