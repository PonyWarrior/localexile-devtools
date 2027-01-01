# Self-test for worktree\remove.ps1 (-Path mode, nested junction unlinking, refusal guards).
$ErrorActionPreference = 'Stop'
$remove = Join-Path $PSScriptRoot 'remove.ps1'
$base = Join-Path ([IO.Path]::GetTempPath()) ("test-remove-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Force -Path $base | Out-Null

function Assert-Refused([string]$label, [scriptblock]$action) {
    $failed = $false
    try { & $action | Out-Null } catch { $failed = $true }
    if (-not $failed) { throw "FAIL: expected refusal for $label" }
    Write-Host "PASS refused: $label"
}

try {
    # 1. Refusal guards
    $driveRoot = [IO.Path]::GetPathRoot($base)
    Assert-Refused 'drive root' { & $remove -Path $driveRoot }

    $mainRepo = Join-Path $base 'main-repo'
    New-Item -ItemType Directory -Force -Path $mainRepo | Out-Null
    'sub/' | Set-Content -LiteralPath (Join-Path $mainRepo '.gitignore')
    git -C $mainRepo init --quiet
    git -C $mainRepo config user.email 'test@example.invalid'
    git -C $mainRepo config user.name 'Test'
    git -C $mainRepo add .gitignore
    git -C $mainRepo commit -m 'init' --quiet
    Assert-Refused 'main repo checkout' { & $remove -Path $mainRepo }

    # 2. Target directory with sentinel file (must survive)
    $target = Join-Path $base 'target'
    New-Item -ItemType Directory -Force -Path $target | Out-Null
    $sentinel = Join-Path $target 'keep.txt'
    'DO_NOT_DELETE' | Set-Content -LiteralPath $sentinel -NoNewline

    # 3. Refuse when -Path itself is a junction
    $topLink = Join-Path $base 'top-link'
    cmd /c mklink /J "$topLink" "$target" | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'mklink top-link failed' }
    Assert-Refused 'reparse point as -Path' { & $remove -Path $topLink }
    if ((Get-Content -LiteralPath $sentinel -Raw) -ne 'DO_NOT_DELETE') { throw 'FAIL: sentinel lost after top-link refusal' }
    cmd /c rmdir "$topLink" | Out-Null

    # 4. Nested junction inside a real clean git worktree must be unlinked WITHOUT touching target
    $fakeWt = Join-Path $base 'wt-nested'
    git -C $mainRepo worktree add --quiet -b test-wt $fakeWt HEAD
    if ($LASTEXITCODE -ne 0) { throw 'git worktree add failed' }
    New-Item -ItemType Directory -Force -Path (Join-Path $fakeWt 'sub\deep') | Out-Null
    $nestedLink = Join-Path $fakeWt 'sub\deep\linked'
    cmd /c mklink /J "$nestedLink" "$target" | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'mklink nested-link failed' }

    & $remove -Path $fakeWt -Force | Out-Host
    if (Test-Path -LiteralPath $fakeWt) { throw "FAIL: $fakeWt still exists" }
    if (-not (Test-Path -LiteralPath $sentinel)) { throw 'FAIL: sentinel inside junction target was deleted!' }
    if ((Get-Content -LiteralPath $sentinel -Raw) -ne 'DO_NOT_DELETE') { throw 'FAIL: sentinel content altered' }
    Write-Host 'PASS nested junction unlinked without deleting target sentinel'
}
finally {
    # Ensure any remaining test links are unlinked before cleanup
    if (Test-Path -LiteralPath $base) {
        function Clean-Links([IO.DirectoryInfo]$dir) {
            foreach ($e in $dir.EnumerateFileSystemInfos()) {
                if ($e.Attributes -band [IO.FileAttributes]::ReparsePoint) {
                    if ($e -is [IO.DirectoryInfo]) { cmd /c rmdir "$($e.FullName)" | Out-Null }
                    else { cmd /c del /q "$($e.FullName)" | Out-Null }
                } elseif ($e -is [IO.DirectoryInfo]) {
                    Clean-Links $e
                }
            }
        }
        Clean-Links ([IO.DirectoryInfo]$base)
        Remove-Item -LiteralPath $base -Recurse -Force -ErrorAction SilentlyContinue
    }
}
Write-Host 'ALL REMOVE.PS1 TESTS PASSED'
