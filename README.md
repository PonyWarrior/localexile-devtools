# LocalExile devtools

Use these tools to find [LocalExile](https://github.com/LocalExile/LocalExile) issues, test changes
in a real game client, monitor local servers and review a PR before pushing.

[Setup](#setup) | [Robot tests](#robot-tests) | [Worktrees](#worktrees) | [Stack monitor](#stack-monitor) | [GitHub tracker](#github-tracker) | [PR review](#pr-review) | [Diagnostics](#diagnostics)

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

## PR review

Read [contributor practices](AGENTS.md) for issue claims, testing and handoff.
Give the [review guide](review/AGENTS.md) and its reusable prompt templates in `review/prompts/`
(`_implementation.md`, `_design-challenge.md`, `_diff-review.md`, `_hardening-pass.md`) to your agent or
follow them yourself. Use [post-review.py](review/post-review.py) to post UTF-8 no-BOM reviews (or PR reply comments with
`--comment`) with read-back verification. Run [preflight.py](checks/reviews/preflight.py) and
[hardening_warn.py](checks/hardening_warn.py) before dispatching reviewers. Fix every valid finding and repeat
both adversarial passes on the full diff until a fresh round finds zero actionable issues and all required
checks pass. Only then push. After maintainer feedback, run the two-tier sequential retrospective gate
(Standard vs Emergency) to update prompts and checks before fixing.

## Productivity tools

- [CoreHarnessKit](checks/core-harness/README.md) — reusable .NET adversarial test kit (`FaultingWorldOutput`, `CoopAreaFixture`, `SaveLockProbe`, `HarnessRunner`) with self-tests.
- [LiveSession](robot/live_session.py) — context manager for live robot runs with safe port allocation, user-client guard (`LOCALEXILE_CLIENT_ROOT`), lock management, SHA-256 backups, and `gm-commands` staging.
- [robot_bridge_client.py](robot/robot_bridge_client.py) — Python client for the optional LECE native-shim bridge.
- [preflight.py](checks/reviews/preflight.py) — pre-push / review preflight checks (incl. `DRAFT-LAYER-MISMATCH`).
- [hardening_warn.py](checks/hardening_warn.py) — heuristic H1–H11 scanner for added diff lines (incl. `ExecutionContext.SuppressFlow()` guard check).
- [verify-hand.py](checks/hand/verify-hand.py) — declarative hand-check runner driven by JSON manifests with mandatory F9 ShadowPlay Extreme Trace marker checks (see [example.json](checks/hand/manifests/example.json)).
- [verify_symbols.py](re/verify_symbols.py) + [poe_3293d_symbols.json](re/poe_3293d_symbols.json) — PE symbol ledger and verifier for 3.29.3d.
- [trace_slice.py](robot/trace_slice.py) — Extreme Trace Phase 1 CLI aligning client NDJSON traces, gateway logs, and WGC QPC frame timestamps (opt-in via `ROBOT_TRACE`).
- LECE native-shim companions (`LECE_TRACE` / `LECE_ROBOT_PORT`) are configured in the optional LocalExile-ClientExtender shim.

## Diagnostics

These checks run without starting a game. Enter your Core path when prompted.

| Check | Command |
| --- | --- |
| Check configuration defaults and password masking | `python devtools_config.py --self-check` |
| Simulate the ClientExtender control interface | `python robot/test_lece.py` |
| Check Core client-control compatibility with LECE 1.6.0 hooks | `node robot/test_client_control.cjs (Read-Host "Core checkout")` |
| Test crash dialog detection using temporary Windows dialogs | `python robot/selftest_exception.py` |
| Check GPU counter parsing and FPS calculations | `python stacks/monitor.py --self-check` |
| Test watcher and noise filter behaviour offline | `node tracker/test_watch.mjs` and `node tracker/test_filter.mjs` |

See [Contributing](CONTRIBUTING.md) to change these tools. Licensed under [MIT](LICENSE).
