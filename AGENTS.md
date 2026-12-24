# Working on LocalExile: practices and lessons learned

Advice for LocalExile contributors and the AI agents working for them, collected while fixing issues and writing
mods with the tools in this repo. It adds to the core repo's own `AGENTS.md` and `CONTRIBUTING.md`; where they
disagree, the core repo wins. Paths below are relative to this repo; settings live in `devtools.toml`
(see `devtools.example.toml`).

## Workflow

Before each push, follow the [PR review guide](review/AGENTS.md) and its prompt templates in
`review/prompts/` (`_implementation.md`, `_design-challenge.md`, `_diff-review.md`, `_hardening-pass.md`).
Post consolidated reviews with `review/post-review.py` from UTF-8 no-BOM files (avoids shell escaping
bugs and accidental `#N` auto-links). Keep your review notes through merge.
After a change request or a maintainer edit, run the sequential retrospective gate first: update the
prompt templates before starting fixes, and add a regression check for what your review missed.

- **Claim an issue before working on it.** Check that nobody is assigned and no open PR covers it
  (`python tracker/shortlist.py` lists candidates, but it cannot see claims made only in comments: read the last
  comments and search open PRs for the subject). Claim it with a comment first, before analysis, code or a worktree;
  otherwise someone else can claim it meanwhile and the work is wasted. One issue per branch, branched from the
  latest `origin/main`.
- **Public posts need the human's approval.** Claims, comments, reviews, issues and PRs are public: an agent drafts
  them and shows them to its human, and posts only after a yes. The same goes for chat servers and other public
  channels.
- **Reproduce first, then write a test that fails without the fix, then fix.** If it does not reproduce, say so on
  the issue instead of guessing a fix.
- **Every feature and fix gets unit tests and robot tests.** Unit tests cover the logic without a client; robot tests
  (`robot/`) drive the drawn client. Run the robot with the change on and off (`robot/auto_run.py <scenario> --ab`):
  steps that need the change must fail when it is off. This also applies to review fixes and every later commit on an
  open PR: new or changed code gets its unit test and a robot run again.
- **Robot tests play like a human.** Drive the client only the way a player would (keys, clicks, chat commands a
  tester would type) and pass only on what shows on screen: OCR (`r.ocr()`), screenshot regions and diffs, reference
  crops. Log lines may explain a failure but never count as a pass; a feature whose result shows only in a log is not
  tested. (Example mods once "passed" on log lines while their on-screen messages never drew.)
- **Randomised outcomes** (currency rolls, drops, rerolls) are never tested with one or a handful of rolls: check the
  candidate pool exhaustively in unit tests, plus 100,000+ seeded rolls, plus 1,000+ live or robot rolls with every
  result logged and checked.
- **A human checks it by hand before the PR.** Give your human numbered steps: how to start the stack and client,
  which account/character, the exact GM commands, where to go, what to click, and what they should see before and
  after the fix. Wait for their confirmation.
- **Independent review of every push.** A reviewer with no stake in the fix (another agent or person) reads
  `git diff origin/main...HEAD` like the project's review bot would: every caller and sibling of changed code (does the
  new code follow how the others do it?), the input cases the change meets and which ones a test or robot covers,
  repo conventions, docs/status edits, and every claim in the PR body. Fix or answer each finding; a fix commit is a
  new HEAD and gets a new review of the whole diff.
- **Self-review checklist before each push:** rebased on current `origin/main`; status docs and docs that describe the
  old behaviour updated (grep for the system and its stats); every hook or opt-in the change relies on is wired; every
  other code path that does the same thing (same packet, same rule) is covered; ordering and races (state stamped
  before it can change, values computed once and reused); no new unused public members; unknowns stated in the PR
  body.
- **Run the project's PR checks locally before pushing**: the same build, tests, docs scan and hygiene checks CI runs,
  in **Release** as CI does (Debug-only builds have hidden Release-only compiler errors and warnings-as-errors). Every
  commit should pass on its own.
- **CI has no game data.** Locally your checkout has the game files, so a test that reads them passes here and fails
  on CI. Mark such tests the way the core repo does (game-files-only test attributes), and before the PR build and
  run the new tests in a clean detached worktree without data.
- **Mutation checks:** prove a test catches the bug by breaking the fix and watching it fail. After restoring a file
  from a copy, touch its timestamp (or use `git checkout` round trips): a restored old mtime makes MSBuild keep the
  mutant's build as up to date.
- **Bundle small fixes.** The core repo allows only a few open PRs per contributor (see its CONTRIBUTING.md; GitHub
  refuses one more). The point of the limit is fewer, larger PRs: collect small fixes on one bundle branch, one commit
  per fix, with a `Closes #N` line for each in the body. Split only when a change is large or unrelated enough to need
  its own review.
- **Tests in the core repo:** contributor PRs must not add or change anything under `tests/` unless the core
  repo's rules say otherwise (check CONTRIBUTING.md and the PR hygiene check before each PR). Keep your unit tests
  in a local, untracked folder, and say in the PR that they were run. For other repos, read their rules first.
- **PR evidence:** client build, steps, before/after observations and short log lines, test names, check results, and
  what was not tested. Never paste account names, keys or local paths.
- **Keep watching your issues and PRs** (`tracker/`): answer reviews, fix failing checks, rebase on conflicts. When an
  upstream commit touches files your branch changed (`tracker/sync.ps1` ALERT lines), read it, then rebase and retest
  now; drop or rescope the work if upstream already fixed it.
- **Split work across agents** when parts are independent (exploration, reviews, test writing, robot runs, log
  analysis) and run them in parallel.
- **Rebase before every review round, the final robot run and every push**: fetch upstream and rebase if behind, so
  reviews and evidence are about the code that will actually be merged.
- **An agent ends a turn only when it is done, blocked or asking**, and says which in its first line: `DONE`,
  `BLOCKED: <what>` or `QUESTION: <what>`. A turn that ends with "Next I'll ..." is a stall nothing wakes up (one sat
  three hours holding a client while others queued). Release the game client before any turn ends. Whoever supervises
  agents treats a "next I'll" result as a stall and sends it on, and runs `robot/idle-locks.ps1` periodically.

## Technical lessons

- **Give the tracker a GitHub token.** Unauthenticated, the API allows 60 requests per hour per IP; with ~75 tracked
  items the watcher hit `403 API rate limit exceeded` and failed every run for 12+ hours. A failed run saves no state,
  so it never recovers on its own. Pass `args.token` (output of `gh auth token`, 5000/hour) when creating the
  automation; it stays in the local automation settings, never in a commit (see `tracker/README.md`).

- **Saves are written only on an area change, logout/disconnect or a clean Gateway exit.** `live.ps1 -Stop`
  force-kills the Gateway, so everything since the character's last area change is lost. Before stopping any stack,
  change area once (`/goto 1_1_town`) or go to character select. Tell human testers the same.
- **One worktree per issue; keep the main checkout on `main`.** Your everyday stack runs from it. Give each worktree its
  own stack with `scripts\dev\live.ps1 -Agent` (its own port block). Never run `-Agent` in the main checkout without
  cleaning up: it records its port block in `data\stack.json`, and your next plain `live.ps1` run starts on those
  ports, where the client cannot log in. If it happened, stop the stack and delete `data\stack.json`. (The robot puts
  `data\stack.json` back when it stops.) For a human's hand check, run the worktree on the default ports
  (`live.ps1 -PortBase 0`) and stop every other stack first, since worktrees may share one client.
- **Junctions:** worktrees often link `Client` (and sometimes `Mods`) somewhere else, and `data\clients\*` link into
  the game client. A recursive delete follows them: one `Remove-Item -Recurse -Force` on a worktree deleted the whole
  game client, and so did a plain `git worktree remove` through `<worktree>\Client`. Never remove a worktree yourself:
  use `worktree/remove.ps1 -Path <worktree>`, which unlinks every junction and symlink first (`cmd /c rmdir <link>`
  removes the link, never its target). Never recursive-delete a path that is or contains a link, a game client,
  server data or a repo you do not own.
- **Never link or copy your own client into a worktree.** Create worktrees with `worktree/new.ps1` (no `Client`) and
  point `Client` at an agent client with `robot/client-lock.ps1 take -Checkout <worktree>`. Full client copies in
  worktrees (`data\clients\<name>`, tens of GB each) once filled a drive to zero; before finishing, check that
  `data\clients` holds only junctions, not real folders.
- **Recursive copies follow links too:** copying `data` copies the game client once per `data\clients\<session>`
  (tens of GB each). Use `robocopy /E /XJ /XD <src>\data\clients` and check the source for reparse points first.
- **Building mods in a worktree whose `Mods` is a junction** writes the main checkout's `Mods\Binaries`, which a running
  main Gateway hot-reloads.
- **Never drive your human's client.** Agents use their own client copies and lock them (`robot/client-lock.ps1`, multi-client
  mode in `devtools.toml`); the robot refuses any client that is not an agent client whose lock the caller holds.
  Single-client mode is for one person running the robot on their own client while not playing.
- **Agents stop only what they started.** Kill only the PIDs your own run launched; never stop a stack or game by
  image name or by checkout path (`taskkill /im`, `live.ps1 -Stop` on a checkout you did not start). A refused start
  must stop nothing. One robot run per checkout at a time: two runs restart each other's stack.
- **Cap the number of stacks by RAM.** A full stack plus a drawn client takes about 5 GB of RAM and about 9 GB of
  commit charge; the commit limit (RAM + page file) is usually hit first (WinError 1455). Measure yours with
  `stacks/loadtest.py` and set `[robot] max_agent_stacks`, keeping room for your own stack. When RAM runs short at
  times (your own heavy jobs), cap agent clients with `client-max.txt` in `[clients] lock_dir` instead of hoping agents
  hold back; never work around the lock.
- **A module that fails to build leaves its old binaries in place**, and a stack started anyway runs the old code: a
  "pass" then proves nothing. The robot refuses to run when `live.ps1` reports that a module or mod did not build; do
  the same in your own runs and fix the build first.
- **MSBuild node reuse** leaves dozens of idle `dotnet MSBuild.dll` workers behind (one machine had ~45, ~7 GB), which
  slows everything that starts later. Set `MSBUILDDISABLENODEREUSE=1` (or pass `-nodeReuse:false`) in agent shells.
- **No `git stash` across worktrees:** all worktrees of a repo share one stash list, so one agent's `git stash pop` can
  apply another worktree's changes. Use a commit on a temporary branch or a patch file.
- **Client exception dialogs and fault injection.** Breaking a client's files on purpose pops game error dialogs,
  which can land on your human's screen: ask first. The robot treats a client exception window as a crash, saves it as
  `exception-window.png`, closes it and kills a client whose dialog will not close.
- **Robot clients run at 30 fps** in and out of focus (`[robot] fps`): uncapped background clients waste GPU and
  starve the stacks around them.
- **LECE control plane tokens stay secret.** With `[robot] backend = auto|lece` the robot gives the client a fresh random
  `LECE_CTL_TOKEN` per run, so LocalExile-ClientExtender writes no token file into the shared client folder. Never log,
  print or commit a control token, and never send a LECE control request to a client your run did not start.
  `wait_state` (LECE `/wait`) is for waiting; a step still passes only on what its screenshot shows.
- **The overlay mod (LocalExile-Mods `mods/overlay`) is optional and never proof.** The robot detects it per client
  (LECE `GET /results`). `r.setup_cmd()` runs a command through it for setup and teardown only, never for the step
  under test; its `results`, `drift` and `packets` are telemetry for diagnosis. Never prove a step by chat output after
  LECE `POST /cmd`: with the mod loaded `/cmd` runs over its bridge and nothing reaches chat (`r.chat` stays on
  client_control). Never send Insert or Home (LECE overlay toggle, mod snapshot); F7-F10 also step or mark its
  checklist. Shots hide an open overlay first and leave the overlay layer out while the mod is loaded.
- **Memory-cap native test runs** (and especially mutation runs) with a Windows job object memory limit and a
  timeout: one runaway test binary can commit tens of GB and take the machine down with it.
- **Don't copy large folders onto the drive your human plays from** while they play; it causes stutter and loading
  hitches.
- **Temporary files** (scratch scripts, dumps, backups, downloads) go in one agreed temp folder, not scattered around
  the repo or the system drive.
- **Watch the temp folder's drive.** Frida (used by `robot/fakefocus.py`) leaves a ~60 MB `frida-<hash>` folder in
  `%TEMP%` per attach when the robot is killed; hundreds of runs once filled a system drive and broke every stack on
  the machine. `fakefocus.attach()` purges stale ones (older than 30 min; folders still in use are skipped); if a drive still fills, look there first.
- **Robot audio muting:** `robot/robot.py` calls `robot/mute_pid.py` (`ISimpleAudioVolume::SetMute(TRUE)`)
  automatically on launch (opt out with `ROBOT_UNMUTE_AUDIO=1`) so background clients never play into the
  user's headset while leaving virtual capture cables (`CABLE Input`) unmuted.
- **Targeted video + audio capture:** `robot/video_capture.py` (with `robot/capture/wgc_capture.cpp` and
  optional `ffmpeg`) records per-HWND H.264 MP4 clips and optional per-PID WASAPI process loopback audio.
  For animation/combat/VFX checks, have an independent vision-capable model watch the entire `.mp4` clip
  end-to-end rather than relying on stills or log lines.
- **Post GitHub text from a file** (`gh ... --body-file` or `review/post-review.py`) written in UTF-8
  without BOM (Python or `[IO.File]::WriteAllText`, never PowerShell 5 `Set-Content -Encoding utf8`). Inline
  non-ASCII or backticked markdown in a PowerShell command line gets mangled.
- **Bot logins:** create a character and press Play in the same `client_control.py --stdio` session; split across
  calls, the bridge forgets the pending create and the client hangs on loading.
- **Long robot loops (hundreds of rolls): wait on the Gateway log, not on the screen.** A 1000-use currency loop
  that polled pixels after fixed sleeps took ~14 s a use; driven by the Gateway log it took ~6 s with the same
  checks. Mark the log size before an action and poll for its exact line (the item id, `cursor: add item N`,
  `(dropped)`) every ~50 ms; read every result from the line the server writes per use; drop items straight from the
  cursor instead of placing and picking them up again; read tooltips on screen only every Nth use (OCR in a background
  process) and say so in the report. Each `r.chat` costs ~2 s, so give items in as few commands as you can. Measure from
  Gateway timestamps (gaps between one use's lines) before guessing where the time goes. Change area every ~25 uses so
  dropped items don't pile up under the click point.
- **Stopping your own robot run early:** Ctrl+C does not reach a run started hidden. Kill your run's own process tree
  (by PID), stop its stack with `live.ps1 -Agent -Stop` in that checkout (yours, under your lock), and put back what
  the scenario's `finish()` would have (e.g. the database copies from the run dir).
- **Test baseline:** keep a note of upstream main's test counts and known flaky tests. A failure not in it: rerun that
  test alone, then on a clean worktree of `origin/main`, before deciding whose it is.
