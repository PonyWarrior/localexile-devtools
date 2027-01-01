# LocalExile devtools

Use these tools to find [LocalExile](https://github.com/LocalExile/LocalExile) issues, test changes
in a real game client, monitor local servers and review a PR before pushing.

[Setup](#setup) | [Robot tests](#robot-tests) | [Extreme Trace](#extreme-trace) | [Hand checks](#hand-checks) | [CoreHarnessKit](#coreharnesskit) | [Worktrees](#worktrees) | [Stack monitor](#stack-monitor) | [GitHub tracker](#github-tracker) | [PR review & preflight](#pr-review--preflight) | [RE symbol ledger](#re-symbol-ledger) | [Diagnostics](#diagnostics)

## Setup

Use PowerShell with Git and Python 3.11+. After cloning, run commands from the devtools root.
For game tests, use Windows 10/11 and a working LocalExile checkout with `scripts/dev/live.ps1`,
a local test account and a character. The GitHub tracker can run without a game client.

```powershell
git clone https://github.com/PonyWarrior/localexile-devtools
cd localexile-devtools
python -m pip install -r requirements.txt
Copy-Item devtools.example.toml devtools.toml
```

### Configuration

Edit the existing entries in your private `devtools.toml`. The [example](devtools.example.toml)
lists every setting. For game tests, set `[core] checkout` to the LocalExile folder, fill in
`[game] account` and `character`, and set the `LOCALEXILE_PASSWORD` environment variable.

```powershell
python devtools_config.py --check
python robot/robot.py self-test
```

These check the setup and image matching without launching the game.
Use `python devtools_config.py --json` to inspect resolved settings with the password masked.
Set `LOCALEXILE_DEVTOOLS_CONFIG` to use another settings file.

## Robot tests

The robot starts local servers and a background client, signs in, runs the test and stops what it
started. **Stop any stack in that checkout first. Never play on the same client copy during a run.**
Use disposable saves. For multiple clients, [reserve a copy first](#multi-client-mode-optional).

### Inventory screen check

Run `python robot/auto_run.py inventory_ocr` for a first live test. It opens and closes the
inventory and checks the title on screen. This requires Windows PowerShell 5.1 and English Windows OCR.
Look in `robot/runs/` for the screenshots, `report.json` and `run.log`.

### Area and login stability

Run `python robot/auto_run.py area_cycle` to change areas and return to character selection
repeatedly. The [scenario](robot/scenarios/area_cycle.py) checks that the client keeps drawing frames. Install the
[gm-commands mod](https://github.com/LocalExile/LocalExile-Mods) under `Mods/` for `/goto`.

### Writing a scenario

Copy [inventory_ocr.py](robot/scenarios/inventory_ocr.py) to `robot/scenarios/my_test.py`.
Each step in `STEPS` performs an action with `do` and retries `check` until success or timeout.

```powershell
python robot/auto_run.py my_test
python robot/auto_run.py my_test --only 1,2
```

To prove the test catches a regression, configure the changed and baseline checkouts with
`ROBOT_CHECKOUT_ON` and `ROBOT_CHECKOUT_OFF`. Mark steps expected to fail on the baseline
with `expect_off=False`, then run `python robot/auto_run.py my_test --ab --serial`.
See [scenario hooks](robot/README.md#writing-a-scenario) and [runner options](robot/auto_run.py).

### Interactive robot

Run `python robot/robot.py up --hold 300` to keep a session open for five minutes.
From a second shell with the same settings, run `python robot/robot.py key I` and then
`python robot/robot.py shot "$PWD/inventory.png"` to inspect the screen.

The robot uses [robot_Config.ini](robot/robot_Config.ini) for display defaults. Set `[robot] fps`
to change the frame cap. Automatic mode uses [ClientExtender](https://github.com/LocalExile/LocalExile-ClientExtender) 1.5+ when available and falls back
to window input. See [backends](robot/README.md#backends) and [optional overlay diagnostics](robot/README.md#optional-overlay-mod).

### Screenshot text and background input

- **OCR** reads saved images without a running game. Try `python robot/robot.py ocr inventory.png`.
  For a region, use `powershell -File robot/ocr.ps1 -Path inventory.png -Box "0,0,800,400"`
  with left, top, width and height in pixels.
- **Fake focus** lets the window backend send input while you work elsewhere. The robot loads
  [fakefocus.py](robot/fakefocus.py) automatically when needed.

### Audio muting (`robot/mute_pid.py`)

Silences Windows WASAPI audio sessions for robot game clients so automated runs never play into your
speakers or headset (pure `ctypes` + Core Audio COM, no extra dependencies).

```powershell
# Mute (1) or unmute (0) a specific game PID
python robot/mute_pid.py <pid> 1

# Continuously mute all agent client sessions (polling interval in seconds, default 0.25)
python robot/mute_pid.py --watch-agents 0.25
```

### Video capture (`robot/video_capture.py` & `robot/capture/wgc_capture.cpp`)

Captures targeted H.264 MP4 clips per-HWND via Windows Graphics Capture (`wgc_capture.exe`, built
from [wgc_capture.cpp](robot/capture/wgc_capture.cpp)) with automatic `PrintWindow` fallback,
optional per-PID WASAPI loopback audio, rolling ring-buffer recording, and QPC frame timestamps.
Use `PRESETS` (`ui`, `combat`, `ring`) from Python scenarios; override the encoder or backend with
`ROBOT_VIDEO_ENCODER`, `ROBOT_FFMPEG`, or `ROBOT_VIDEO_BACKEND=printwindow`.

### Reusable live sessions (`robot/live_session.py`)

Python context manager for custom live robot scripts. Handles Hyper-V-safe port allocation, user-client
protection (`LOCALEXILE_CLIENT_ROOT`), client lock acquire/release, SHA-256 file & DB backups with
guaranteed restore on exit, temporary `gm-commands` staging (`LOCALEXILE_SERVER_ROOT`), and Extreme
Trace environment wiring. Also exports `assert_audio_fired` (log pattern match after a byte offset or
PCM WAV peak amplitude check) and `assert_animation_frames` (consecutive frame-delta check for
transient animations).

```python
from pathlib import Path
from robot.live_session import LiveSession, assert_animation_frames, assert_audio_fired

with LiveSession(
    owner="my-check",
    checkout=Path("<core-worktree>"),
    client_dir=Path("<agent-client-copy>"),
) as sess:
    # sess.port_base, sess.env, sess.verify_logs(...)
    assert_audio_fired(log_path=sess.gateway_log, since_offset=0, timeout_ms=500)
    assert_animation_frames(capture_fn, rect=(0, 0, 128, 128), duration_ms=500, samples=5)
```

### Matrix runner (`robot/matrix_runner.py`)

Runs a declarative `State x Modifier x Mode x Input` matrix (explicit `cells` or Cartesian axes), records
per-cell status (`PASS` / `FAIL` / `SKIP`), duration, and gateway log deltas (`CRIT`/`ERROR`/`Unhandled`/`VEH`),
and emits `matrix_report.json` + `matrix_report.md`.

```powershell
python robot/matrix_runner.py --spec matrix.json --out out_dir --gateway-log logs/live-gateway.log --execute my_mod:run_cell
```

### Robot Bridge client (`robot/robot_bridge_client.py`)

Stdlib-only TCP JSON-lines client for the optional ClientExtender localhost bridge
(`LECE_ROBOT_PORT`). Supports background input (`move`, `click`, `key`, `text`), trace dumps
(`trace_dump`), and UI inspection (`query_ui`, `query_atlas_nodes`, `query_tooltip`,
`query_atlas_summary`).

```python
from robot.robot_bridge_client import RobotBridgeClient

with RobotBridgeClient(port=27411) as bridge:
    print(bridge.ping())
    print(bridge.query_ui())
    bridge.key(0x49)  # 'I'
    bridge.trace_dump()
```

## Extreme Trace

Aligns ClientExtender native-shim NDJSON traces (including `F9` ShadowPlay ring dumps and fatal-crash
auto-dumps), server `live-gateway.log` packets, and WGC QPC frame timestamps onto a single timeline.
Enable trace wiring in robot runs with `ROBOT_TRACE=1` (and `LECE_TRACE` in the optional
ClientExtender native shim).

```powershell
python robot/trace_slice.py --trace lece_trace.ndjson --gateway live-gateway.log --timestamps frames.timestamps.txt --summary --clicks --hooks --packets
python robot/trace_slice.py --trace lece_trace.ndjson --around 12.5 --window 4.0 --out slice.txt
```

## Hand checks

[verify-hand.py](checks/hand/verify-hand.py) runs declarative human verification sessions from JSON
manifests (see [example.json](checks/hand/manifests/example.json)). It keeps `-PortBase 0` so
`Game.patched.exe` connects to stock Auth `20493`, picks the first free TCP port `>= 22001` outside
Windows `netsh` excluded ranges for `Game_PATCH_URL` / `Game_PATCH_WEB_ROOT`, stages files with
SHA-256 backup/restore, and enforces the `F9` ShadowPlay Extreme Trace binary marker guard on staged
native shims. Set `LOCALEXILE_CLIENT_ROOT` (or `client_dir` in the manifest) to your test client.

```powershell
# Validate manifest, hashes, and Extreme Trace markers without launching
python checks/hand/verify-hand.py checks/hand/manifests/example.json --dry-run

# Pre-hand-check gate: validate manifest + optional matrix and catalog JSON reports
python checks/hand/verify-hand.py checks/hand/manifests/example.json --precheck --matrix-report out_dir/matrix_report.json --catalog-report out_dir/catalog_report.json

# Stage files, start the server stack, and launch the client (--trace forces trace env on)
python checks/hand/verify-hand.py checks/hand/manifests/example.json --start --trace

# Stop the stack and restore all backed-up files with SHA-256 verification
python checks/hand/verify-hand.py checks/hand/manifests/example.json --stop
```

Pass `--allow-no-trace` only when intentionally testing a shim without Extreme Trace compiled in.

## CoreHarnessKit

Reusable .NET adversarial test kit under [checks/core-harness/](checks/core-harness/README.md) for
local Core PR scratch harnesses (Core forbids committing `tests/`). Provides `FaultingWorldOutput`,
`FakePeer`, `CoopAreaFixture`, `SaveLockProbe`, and `HarnessRunner`.

```powershell
# Run a scratch harness that references checks/core-harness/CoreHarnessKit.csproj
dotnet run -nodeReuse:false -p:CoreRepoRoot=<core-worktree-path>

# Run CoreHarnessKit's own self-tests
dotnet run -c Release -nodeReuse:false --project checks/core-harness/CoreHarnessKit.SelfTests/CoreHarnessKit.SelfTests.csproj -p:CoreRepoRoot=<core-worktree-path>
```

See [checks/core-harness/README.md](checks/core-harness/README.md) for a complete `csproj` and `Program.cs` template.

## Worktrees

### Create an isolated checkout

Run `powershell -File worktree/new.ps1 -Issue 123 -Slug crash-on-login` to create
`fix/123-crash-on-login` from `origin/main`. It copies mods, data and configuration.
Run `npm install` once in the main checkout's `Tools/ooz` so the worktree can share its dependencies.
The lock command below links a test client to the new checkout.

### Multi-client mode (optional)

In `[clients]`, set `lock = true` and `user` to your personal client folder. Under
`[clients.agents]`, list separate test copies. Use the worktree path printed by the creation script
and a unique owner name. Run each command only after the previous one succeeds.

```powershell
$env:ROBOT_CHECKOUT = Read-Host "Worktree path"
powershell -File robot/client-lock.ps1 take -Owner fix-123 -Checkout $env:ROBOT_CHECKOUT
python robot/auto_run.py inventory_ocr --owner fix-123
```

Even if the test fails, wait for the game to exit, restore any client changes and run
`powershell -File robot/client-lock.ps1 release -Owner fix-123`.
For interactive sessions, set `ROBOT_LOCK_OWNER` to the owner while the lock is held.
Clear the checkout override with `Remove-Item Env:ROBOT_CHECKOUT` when done.

### Inspect client locks

Run `powershell -File robot/client-lock.ps1 status` to see who holds each copy.
Use `powershell -File robot/idle-locks.ps1 -Minutes 30` to list older locks with no game running.
Confirm the owner has finished before releasing a lock. See [lock settings](robot/README.md#multi-client-mode-optional).

### Remove a worktree

**Save your changes first. Removal discards files in the worktree.** Stop the stack and release
its client lock. Run `powershell -File worktree/remove.ps1 -Path (Read-Host "Worktree path")`.
The script unlinks junctions before deleting the directory and keeps the branch by default.
Manual recursive deletion can erase the linked game client.

## Stack monitor

Run `.\stacks\monitor.cmd` to open the read-only dashboard, or run `python stacks/monitor.py`
and visit [localhost](http://127.0.0.1:8765/) on the default port. Check server ports, CPU,
memory, robot progress and client screenshots. Each sample reads the IPv4 TCP listener table once
for all checkouts; a port marked up has a loopback or wildcard listener, which alone does not prove
a server is healthy. Keep it local because screenshots may be private.
Configure [PresentMon](https://github.com/GameTechDev/PresentMon) for FPS and 1% lows.
If FPS is missing, check for abandoned tracing sessions with `logman query -ets` before restarting PresentMon.

![Stack monitor showing five local stacks](docs/stack-monitor.jpg)

### Load test

Stop playing first. With the monitor running and client locking disabled, run `python stacks/loadtest.py --max 2`.
It adds one stack and client at a time to measure capacity. [hold.py](stacks/hold.py) keeps
each session logged in during measurement. Without PresentMon the FPS limit is skipped.
Find `result.json` and `log.txt` under `stacks/loadtest-results/`.
Use the result to set `[robot] max_agent_stacks`. The test leaves reusable worktrees next
to the checkout. Use the [removal script](#remove-a-worktree) to clean them up.

## GitHub tracker

Set `[tracker] github_user` in `devtools.toml`. See the [tracker guide](tracker/README.md)
for scheduling and saved state.

### Issue shortlist

Run `python tracker/shortlist.py` with an authenticated GitHub CLI (`gh`). Open
`tracker/shortlist.md` for unassigned issues with no matching open PR. Check the comments
for existing claims before picking one.

### Issue and PR watcher

Run `node tracker/run-watch.mjs` with Node.js 18+. The first run quietly saves a baseline.
Run it again to see new comments, reviews, CI results and status changes on items involving you.
The runner loads [watch.js](tracker/watch.js) and prints changes without posting anything.

### Upstream sync and overlap alerts

Run `powershell -File tracker/sync.ps1` with the upstream repository configured as `origin`
in your Core checkout. It fetches upstream and fast-forwards local `main` when possible
if no worktree has it checked out. **Setting `[tracker] fork` also enables updates to your
fork's remote `main` through `gh`.** Leave it empty to skip remote updates.

The script calls [sync-alerts.py](tracker/sync-alerts.py) to flag overlapping files and issue
numbers. Read each `ALERT` to decide which branch needs another test or rebase.

## PR review & preflight

Read [contributor practices](AGENTS.md) for issue claims, testing, and handoff.
Give the [review guide](review/AGENTS.md) and its reusable prompt templates in `review/prompts/`
(`_implementation.md`, `_design-challenge.md`, `_diff-review.md`, `_hardening-pass.md`) to your agent or
follow them yourself. Fix every valid finding and repeat both adversarial passes on the full diff until a
fresh round finds zero actionable issues and all required checks pass. Only then push. After maintainer
feedback, run the two-tier sequential retrospective gate (Standard vs Emergency) to update prompts and
checks before fixing.

### Mechanical preflight (`checks/reviews/preflight.py`)

Runs mechanical diff and PR-draft checks before LLM review or push (line length `>120`, banned patterns,
SHA/project-count accuracy, `#N` auto-link guards, `DRAFT-COLLAPSED-NEWLINES`, `DRAFT-BAD-PATH`,
`DRAFT-LAYER-LABEL`, `DRAFT-CHECKS-EMPTY`, `DRAFT-LAYER-MISMATCH`, `CS-COMMENT-URL`, `TEST-HARDCODED-LINE-REF`,
`MERGE-CONFLICT`, and optional `core`/`lece`/`mods`/`waypoint` repo-kind checks).

```powershell
python checks/reviews/preflight.py --repo <checkout-path> --base origin/main --head HEAD --draft pr-draft.md --repo-kind core
python checks/reviews/preflight.py --repo <checkout-path> --base origin/main --warn-only --json
```

### Hardening diff warnings (`checks/hardening_warn.py`)

Heuristic H1–H11 scanner for added diff lines (including `ExecutionContext.SuppressFlow()`, off-frame
`.Monsters`/`Task.Run` in unload, `CTS.Dispose()`, `SearchOption.AllDirectories`, `FileInfo.Length` TOCTOU,
`TrimEnd` separator / `Path.IsPathRooted`, POSIX `open`/`openat` without `O_NONBLOCK`, surrogate slicing,
bare `SendWorld*`, and test `SetEnvironmentVariable` without `[Collection(...)]`).

```powershell
python checks/hardening_warn.py --repo <checkout-path> --base origin/main --head HEAD
python checks/hardening_warn.py --self-test
```

### Posting reviews and comments (`review/post-review.py` & `checks/reviews/gh-comment.py`)

Posts UTF-8 no-BOM GitHub PR reviews, issue comments, or PR bodies via `gh`, enforces the strict 2-bucket
rule (no `Non-blocking` headings; no `Optional`/`Required`/`Follow-up`/`Adjacent` headings in `APPROVE`
reviews), runs GitHub's `POST /markdown` GFM preview gate (`checks/reviews/gh_markdown_check.py`) to catch
accidental `#N` auto-links (`--allow-issue-link` to override), optionally checks cited C# paths
(`--repo-dir`), and reads back the posted body to verify integrity.

```powershell
# Submit a new PR review
python review/post-review.py --repo LocalExile/LocalExile --pr 1234 --event REQUEST_CHANGES --commit-id <head-sha> --body-file review.md

# Update an existing review body
python review/post-review.py --repo LocalExile/LocalExile --pr 1234 --review-id <review-id> --body-file review.md

# Post a PR/issue comment (or update with --comment-id)
python review/post-review.py --repo LocalExile/LocalExile --pr 1234 --comment --body-file reply.md

# Validate markdown with GitHub POST /markdown before posting via gh
python checks/reviews/gh-comment.py --repo LocalExile/LocalExile --number 1234 --target pr-comment --body-file reply.md --preview-only
```

### Procedure size budgets (`checks/check-procedures.py`)

Verifies that `AGENTS.md`, `review/AGENTS.md`, and `review/prompts/*.md` stay within byte budgets and
without excessively long lines (`<= 1,400` chars). Supports `--hardlink A B` to check hardlink integrity.

```powershell
python checks/check-procedures.py
python checks/check-procedures.py --self-test
```

## RE symbol ledger

[poe_3293d_symbols.json](re/poe_3293d_symbols.json) tracks verified PoE 3.29.3d function RVAs, vtable
slots, and data pointers. [verify_symbols.py](re/verify_symbols.py) validates the ledger against a
stock `PathOfExileSteam.exe` (read-only) and optionally scans a ClientExtender source tree for
hardcoded RVAs/VAs missing from the ledger.

```powershell
python re/verify_symbols.py --exe "<path-to>\PathOfExileSteam.exe"
python re/verify_symbols.py --exe "<path-to>\PathOfExileSteam.exe" --skip-sha256 --lece-src "<lece-checkout>\src"
```

## Diagnostics

These checks run without starting a game. Enter your Core path when prompted.

| Check | Command |
| --- | --- |
| Check configuration defaults and password masking | `python devtools_config.py --self-check` |
| Simulate the ClientExtender control interface | `python robot/test_lece.py` |
| Check Core client-control compatibility with LECE 1.6.0 hooks | `node robot/test_client_control.cjs (Read-Host "Core checkout")` |
| Test crash dialog detection using temporary Windows dialogs | `python robot/selftest_exception.py` |
| Test LiveSession, MatrixRunner, Robot Bridge client, and trace_slice offline | `python -m unittest discover -s robot/tests -p "test_*.py" -v` |
| Test review preflight and GitHub markdown checks offline | `python -m unittest discover -s checks/reviews -p "test_*.py" -v` |
| Test hardening diff scanner self-check and unit tests | `python checks/hardening_warn.py --self-test` and `python -m unittest checks/test_hardening_warn.py -v` |
| Test review poster validation self-test | `python review/post-review.py --self-test` |
| Test procedure budget guard | `python checks/check-procedures.py --self-test` and `python checks/check-procedures.py` |
| Test junction-safe worktree removal guards | `powershell -File worktree/test-remove.ps1` |
| Test declarative hand-check runner offline | `python -m unittest discover -s checks/hand -p "test_*.py" -v` |
| Test RE symbol ledger verifier offline | `python -m unittest discover -s re -p "test_*.py" -v` |
| Run CoreHarnessKit self-tests | `dotnet run -c Release -nodeReuse:false --project checks/core-harness/CoreHarnessKit.SelfTests/CoreHarnessKit.SelfTests.csproj -p:CoreRepoRoot=(Read-Host "Core checkout")` |
| Check GPU counter parsing and FPS calculations | `python stacks/monitor.py --self-check` |
| Test watcher and noise filter behaviour offline | `node tracker/test_watch.mjs` and `node tracker/test_filter.mjs` |

See [Contributing](CONTRIBUTING.md) to change these tools. Licensed under [MIT](LICENSE).
