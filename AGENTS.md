# Working on LocalExile: practices and lessons learned

Advice for LocalExile contributors and the AI agents working for them, collected while fixing issues and writing
mods with the tools in this repo. It adds to the core repo's own `AGENTS.md` and `CONTRIBUTING.md`; where they
disagree, the core repo wins. Paths below are relative to this repo; settings live in `devtools.toml`
(see `devtools.example.toml`).

Quick links: [PR review guide](review/AGENTS.md) | [Implementation prompt](review/prompts/_implementation.md) |
[Design challenge](review/prompts/_design-challenge.md) | [Diff review](review/prompts/_diff-review.md) |
[Hardening pass (H1–H11)](review/prompts/_hardening-pass.md) | [Review poster](review/post-review.py)

## Hard Guardrails

- **Never merge a PR without explicit current-turn approval.** Do not merge a pull request or land it on a target
  branch without the human's direct, explicit approval in the current turn after naming the exact PR(s). Adjacent
  approval ("do both", "do it", "go ahead", "yes", or agreeing to a plan) never authorizes merging.
- **Public actions need human approval.** Claims, comments, reviews, issues, PRs (especially on the upstream Core
  repo), and chat-server messages are public: draft them and wait for explicit approval each time before posting
  or opening. (Check each repository's own policy for pushes and PRs; the merge guardrail above applies to every repo.)
- **Manual human check before opening a PR.** Complete automated checks first, then wait for a human to run and
  confirm the hand check before opening a PR.
- **Never delete through links or NTFS junctions.** List exact targets and sizes first; find reparse points
  (`Get-ChildItem -Recurse -Force -Attributes ReparsePoint`), unlink each with `cmd /c rmdir <link>`, and re-list
  before removing anything. Never run `Remove-Item -Recurse`, `rm -rf`, `rd /s`, or plain `git worktree remove`
  on any path that is or contains a link/junction, a drive root, a user folder, a game client, server data, or a
  repo you do not own. Always use `worktree/remove.ps1 -Path <worktree>`.
- **Never copy game clients.** Recursive copies follow `data\clients\<name>` junctions (tens of GB each).
  Use `robocopy /E /XJ /XD <src>\data\clients` and check the source for reparse points first. Before finishing,
  verify `data\clients` holds only junctions, not real folders.
- **Never drive your human's client.** Agents use dedicated agent client copies and hold locks via
  `robot/client-lock.ps1` (multi-client mode in `devtools.toml`). Never install builds, modify `Mods`/`Art`, or
  launch games on the human's client, and never take, release, or break another owner's lock.
- **No `live.ps1 -Agent` in the main checkout.** It writes its port block to `data\stack.json`, breaking the next
  plain `live.ps1` login. Always use a worktree. (Recovery: stop the stack and delete `data\stack.json`.)
- **Keep images out of orchestrator context.** Delegate screenshot/image inspection to a lightweight subagent
  and work from its text report (except images the user directly attaches).
- **Keep published outputs free of private info.** Never paste account names, passwords, tokens, keys, local
  machine paths, or capture artifacts into PRs, reviews, issues, or committed files.

## Implementation & Review Discipline

- **Reference lookup first.** Check local documentation, wiki mirrors, repo `Agents/docs`, `Agents/status`,
  specs, and shipped headers/binaries before guessing game mechanics or falling back to web search.
- **Reproduce first, then write a failing test, then fix.** If a bug does not reproduce, report that on the issue
  instead of guessing a fix.
- **Surgical scope.** Make the smallest complete change that solves the task. Do not refactor unrelated code,
  remove pre-existing dead code unasked, or mix unrelated fixes in one diff.
- **Design challenge before big changes.** Follow [`review/prompts/_implementation.md`](review/prompts/_implementation.md)
  before editing: trace callers, sibling paths, data owners, and reset/switch/copy/eviction sites. For complex
  changes (shared state, lifecycle, persistence, protocol, compatibility), send the design and invariant matrix
  to an independent reviewer using [`review/prompts/_design-challenge.md`](review/prompts/_design-challenge.md)
  and resolve objections against source before writing code.
- **Exhaustive edge-case brainstorming before coding and testing.** List every edge case, boundary condition,
  failure mode, and user interaction (insufficient resources/points, zero/max/boundary counts, refused/invalid
  actions, state persistence across relog/reopen/preset-switch, every variant/tier/size, visual/audio feedback,
  rollback/cleanup). Test all of them automatically (unit + live robot) and fix every defect found so a human
  hand check only evaluates subjective/visual feel.
- **Stock-template & per-node-kind parity checks.**
  - Whenever appending or modifying `.datc64` / `client.db` rows, diff every non-string column against a stock
    row of the exact same kind (respec cost, flags, skill types, FK arrays) and assert parity in verification
    scripts — never assume zero defaults or copy from a different node kind.
  - When extending a feature from one node kind or tier to another (for example, static socket to nested cluster
    socket), verify every hooked feedback and lifecycle path (allocation animation, audio, refund count,
    unsocket, hover) on the new node kind statically and live before handing off.
- **Hot-path, locking, and ABI invariants.**
  - **Zero unmodded hot-path allocations:** guard `ToList()`/LINQ/snapshot allocations behind a cheap `Has...`
    check when no mod or feature is active.
  - **No hooks/callbacks/sends/stores under locks or transactions:** never invoke callbacks, hooks, network
    sends, blocking P/Invoke, or nested store calls inside locks or `Saves.Atomically` (`SaveDatabase._gate`).
    Re-read account/league-scoped state inside the transaction and abort rather than clamping insufficient
    currency/points to `0`.
  - **ECMA-335 `public volatile` ABI rule:** never add `volatile` to a public field (it emits `modreq(IsVolatile)`
    and breaks already-compiled consumers). Use `Volatile.Read`/`Volatile.Write` instead. Likewise, never remove,
    rename, or add optional parameters to existing public methods/records — add an overload (and `[Obsolete]`
    alias for renames).
  - **Numeric and lifetime safety:** guard floats/doubles with `!float.IsFinite`/`!double.IsFinite`, use `double`
    for extreme-finite coordinate deltas/distances, and avoid `ConditionalWeakTable` strong key-ref cycles.

## Adversarial Review Loop & Learning Gates

Before pushing, opening, or updating any PR, follow the [PR review guide](review/AGENTS.md) and loop until
**`0` Major, `0` valid Minor, and all required checks pass on the exact reviewed HEAD**.

- **Independent two-pass review gate:** Run two fresh, read-only, independent reviewer sessions (never the
  implementer) and collect both reports before sharing findings:
  1. **Diff Review** using [`review/prompts/_diff-review.md`](review/prompts/_diff-review.md) against
     `git diff origin/main...HEAD` (callers, siblings, conventions, docs/status drift, PR claims).
  2. **Claim-free Hardening Pass (H1–H11)** using [`review/prompts/_hardening-pass.md`](review/prompts/_hardening-pass.md)
     without the author's explanation, PR text, or prior reviews. Every key `H1`–`H11` gets either numbered
     findings or `Hn: n/a because <specific check>`.
- **Round 1 vs. Round 2+ delta scoping:** Round 1 audits the entire diff. On Round 2+ (after fixes), scope both
  passes to verifying prior findings are closed and checking newly changed/touched lines plus direct callers for
  regressions (do not re-audit unchanged code to invent new Minors/Nits). Restart a full Round 1 only after a
  rebase altering touched files or a major design rewrite.
- **No buried non-blocking footnotes.** Never downgrade real defects (unmodded hot-path allocations/regressions,
  hooks/callbacks inside locks or `Saves.Atomically`, `ConditionalWeakTable` cycles, missing `IsFinite` guards)
  to non-blocking Nits, footer notes, or H-line remarks. Only cosmetic/style issues are Nits. Missing proof or
  unresolved questions block publication.
- **Self-review feedback loop:** Whenever independent diff review or hardening catches a *new*, generalizable
  `Major`/`Minor` defect pattern not yet covered by the prompt templates (or a pattern Hardening caught that
  Diff Review missed), fold a concise 1-line rule into `review/prompts/_implementation.md` (and
  `_diff-review.md` / `_hardening-pass.md` as applicable) before launching the next implementation or fix pass.
  Skip one-off typos and repo-specific quirks.
- **Mandatory sequential post-maintainer-review retrospective gate:** Whenever an upstream maintainer review (or
  CI/hygiene failure) catches real `Major`/`Minor` issues on a PR that already passed your own Diff Review and
  Hardening Pass, run a retrospective and commit updates to `review/prompts/{_implementation,_diff-review,_hardening-pass}.md`
  **FIRST** — wait until it completes before dispatching any fix pass. **Never run the retrospective and fix
  passes in parallel**, or fix agents will repeat the missed assumptions.
- **12-item pre-push checklist:**
  1. Rebased on current `origin/main` (`git fetch`, 0 behind).
  2. Status docs updated for behavior changes.
  3. Contradictory docs fixed (grep skill/item/system, stats, and identifiers).
  4. Every relied-on hook or opt-in is wired.
  5. Every sibling path is covered (grep packet ID / helper).
  6. Ordering and races checked (stamp before state changes; compute once, reuse).
  7. Upstream `tests/` policy respected (Core `tests/` is maintainer-only; keep contributor tests local).
  8. No new unused public members (real callers required).
  9. Every PR claim backed by test, robot run, or live evidence on the exact HEAD.
  10. Unknowns stated honestly in the PR body (no silent assumptions).
  11. Independent Diff Review (`Open findings: 0`) and claim-free Hardening Pass (`H1`–`H11`) clean on HEAD.
  12. Local Release PR checks / `prepush` script passed on the exact final HEAD (any amend, even docs-only,
      requires a rerun).

## Reviewing Other Contributors' PRs

See [`review/AGENTS.md`](review/AGENTS.md) for the full review checklist.

- **Queue and re-review trigger:** Process one PR at a time. Re-review only on a new explicit review request after
  the last review (commits, edits, mentions, labels, and CI alone do not qualify). Confirm the PR is open and
  non-draft on the exact reviewed head SHA before starting and before posting.
- **Level B scope split (Required vs. Optional / Adjacent):** Split every review with findings into two explicit
  sections — never append `(Non-blocking notes: ...)` footers:
  1. **`### Required Changes (In Scope)`** — defects introduced, regressed, or left incomplete by the PR's diff,
     or pre-existing bugs that prevent the PR's stated change from working. Never soften real in-scope defects.
  2. **`### Optional / Adjacent Issues Found (Out of Scope)`** — real, source-verified pre-existing defects in
     surrounding code that the PR did not introduce, regress, or depend on (same proof bar: callee source proof,
     exact `file:line`, concrete trigger/impact). Explicitly state that the author does not have to fix them in
     this PR, **but an explicit reply on each item is required before clearing `BLOCKED`** (include in this PR or
     defer to a tracking issue).
  - If `Required > 0` OR `Adjacent > 0`, post `CHANGES_REQUESTED`, keep `BLOCKED`, and remove `Ready To Merge`.
  - Clearing `BLOCKED` requires **both**: (1) all Required items fixed and verified, and (2) an explicit author
    decision on every Adjacent item. For deferred Adjacent items, duplicate-check open issues, file tracking
    issue(s) labeled `review-followup` (citing exact `file:line`, trigger, and source PR), link them in the
    review, and do not re-block the PR on an already-deferred tracked item.
- **Pre-posting mergeability check & conflicts:** Right before posting any review, query
  `mergeable,mergeStateStatus,maintainerCanModify` alongside state, head SHA, base, labels, and checks (re-query
  once after 2–3 s if `mergeable == UNKNOWN`). If a PR is code-clean (`0` findings) but conflicting:
  - **Trivial conflict, not stacked on an unmerged base PR, and pushable** (same-repo branch or
    `maintainerCanModify == true`): rebase/resolve in a clean worktree, verify Release build + tests
    (`-nodeReuse:false`), push with `--force-with-lease`, wait for CI green + `MERGEABLE`, then `APPROVE` +
    `Ready To Merge`.
  - **Stacked on an unmerged base PR, non-trivial semantic conflict, or unpushable:** do **not** `APPROVE` yet —
    post `CHANGES_REQUESTED` + keep `BLOCKED`, noting code review passed on `<sha>` and holding approval until
    rebased cleanly. Dismiss any stale `APPROVED` review on a now-conflicting PR.
- **Fork CI approval:** Check actual GitHub Actions runs on the reviewed head even if aggregate status looks
  green. For fork `pull_request` runs awaiting approval (`action_required`), verify CI execution is safe before
  approving; wait for success before applying `Ready To Merge`.
- **Safe UTF-8 posting (`review/post-review.py`):** Post consolidated reviews with
  `python review/post-review.py --repo <repo> --pr <n> --commit-id <sha> --event <APPROVE|REQUEST_CHANGES|COMMENT> --body-file <utf8.md>`.
  Write body files in UTF-8 **without BOM** (Python or `[IO.File]::WriteAllText`, never PowerShell 5
  `Set-Content -Encoding utf8`). Never inline backticked markdown in a PowerShell command line, which mangles
  escapes and strips backticks. Avoid accidental `#N` auto-links (for example, write `item 1` instead of
  `Item #1`). `post-review.py` validates encoding/control chars and verifies read-back parity.

## Evidence, Tests & Hand-Check Verification

- **Every feature and fix gets unit tests and robot tests.** Run the robot with the change on and off
  (`robot/auto_run.py <scenario> --ab`): steps needing the change must fail when off. This applies equally to
  review fixes and later commits on an open PR.
- **Play like a human.** Drive the client only via player inputs (keys, clicks, chat commands) and pass only on
  on-screen evidence: OCR (`r.ocr()`), screenshot regions/diffs, reference crops. Log lines explain failures and
  never count as a pass.
- **Proof hierarchy & no untested items in PR bodies.** Verify every "unknown" or "not run live" claim before
  handing a PR to a human. PR bodies must not list items as `not tested` / `untested` / `not tested live`. Only
  genuinely unreachable paths may be noted as `unreachable in game: <why>` with a local test. Proof order:
  (1) on-screen result; (2) client-side LECE probe (item ID, entity, timer); (3) gateway log lines only as a
  labelled `log-only` stopgap.
- **Independent video review (`.mp4`) vs. static screenshots.** For monster, animation, combat, projectile, or
  VFX parity checks, never declare ready from `0 [CRIT]` logs or extracted stills alone — stills miss snaps,
  freezes, sliding, clipping, pacing, and transition bugs. Record a continuous 30–60 s gameplay clip (covering
  combat, transitions, and death) with `robot/video_capture.py` (optionally with per-PID WASAPI audio) and have
  an **independent vision-capable model** (never the implementer) watch the entire `.mp4` clip end-to-end
  (2–4 FPS, zero skipped seconds, side-by-side against reference footage when available) to verify smooth motion,
  cadence/recovery, facing, projectiles, and VFX/SFX timing. Use a lighter image-capable check for static
  screenshots rather than invoking full video review.
- **Random outcomes.** Never test with a handful of rolls: check the candidate pool exhaustively in unit tests,
  plus 100,000+ seeded unit rolls, plus 1,000+ live or robot rolls logged and checked.
- **Standard tiered maps.** Use standard tiered map items accepted by the map device, never legacy named maps.
- **CI has no game data.** Mark tests that read level/game files with the repo's game-files-only attribute, and
  verify in a clean detached worktree without game data in **Release** mode.
- **Mutation checks.** Prove a test catches the bug by breaking the fix and watching it fail. After restoring a
  file from a backup copy, touch its timestamp (or use a `git checkout` round trip) so MSBuild rebuilds.
- **Test baseline.** Keep a note of upstream `main`'s test counts and known flaky tests. Investigate unexpected
  failures alone and on a clean `origin/main` worktree before attributing them to your branch.
- **Adversarial UI & stock-parity checks before hand checks.** Before handing a feature to a human, verify cancel
  modals, repeated open/close, retry/error states, sibling paths, and stock-parity geometry/audio/FX — never
  happy-path-only.
- **Hand-check launcher freshness, preflight, and end-to-end deploy check.** Whenever committing a fix or
  rebuilding a DLL/asset/`.datc64`/`.psg` overlay/paired DB used by a hand-check launcher:
  1. Update all pinned SHAs and artifact paths together (no stale staging copies), verify SHA-256 digests, and
     actually run the launcher's preflight check before reporting ready.
  2. Smoke-test paired `client.db` databases with `WorldLoader.Load` (confirm clean exit `0`).
  3. Test the actual launcher's deploy + start path **end-to-end on a dedicated agent client** — never rely only
     on `--dry-run` or a separate scratch deploy script. Verify every user-facing step/command (no `Unknown area`
     or missing-mod warnings, 0 crashes/errors) and clean restore.
  4. Update the hand-check document atomically with the exact new HEAD/launcher and verify the section is visible
     (not hidden or marked not-ready).
- **Single-command fenced hand-check blocks.** Give human testers numbered steps (stop other stacks, check ports
  against `data\stack.json`, account/char, exact commands, where to go, what to click, before vs. after,
  `/goto 1_1_town` before stopping). Put each in-game chat command in its own fenced ```` ```text ```` block
  rather than inline backticks so markdown renderers show a one-click Copy button.
- **PR evidence:** client build, steps, before/after observations and short logs, test names, Release check
  counts, current base/head SHAs, and any remaining unknowns (redacted of personal paths, accounts, and keys).

## Robot Tests, Clients, Audio & Locks

- **Own-lock enforcement.** Always run with `--owner "<task>"` (or `ROBOT_LOCK_OWNER`). `robot/robot.py` checks
  ownership before start, every input/RPC/stop, `prepare()`, and `finish()`, and attaches only to the locked
  checkout's client.
- **Execution limits (include in every robot brief).** Provide a runnable scenario, required evidence, and a
  deadline. If a scenario is missing or code changes are needed, return `BLOCKED` immediately (do not rewrite
  the harness or loop on guesses). Allow at most 1 retry for a clear transient failure or screenshot-supported
  correction; stop at the same blocker or deadline (default 15 min including setup). Always finish cleanup,
  verify restored hashes, and release the owned lock even past the deadline.
- **Agents stop only what they started.** Kill only PIDs launched by this run; never stop stacks/games by image
  name or checkout path (`taskkill /im`, unowned `live.ps1 -Stop`). One robot run per checkout at a time.
- **Cap stacks by RAM.** A full stack plus drawn client uses ~5 GB RAM and ~9 GB commit charge (WinError 1455
  hits commit limit first). Measure yours with `stacks/loadtest.py`, set `[robot] max_agent_stacks`, and respect
  any lower local cap file (`client-max.txt`).
- **Robot audio mute guard.** Robot clients must never play sound into the user's headset. `robot/robot.py`
  automatically calls `robot/mute_pid.py` (`ISimpleAudioVolume::SetMute(TRUE)`) on the client PID (opt out with
  `ROBOT_UNMUTE_AUDIO=1`), while leaving virtual audio cables (for example, `CABLE Input`) unmuted. Route
  `robot/robot_Config.ini` to a virtual cable with zeroed volumes, and ensure any custom robot driver or WASAPI
  loopback run also calls `mute_pid.mute_process(pid)` (or routes to a virtual cable).
- **30 fps cap.** Robot clients run at 30 fps in and out of focus (`[robot] fps`) to avoid wasting GPU and
  starving neighboring stacks.
- **LECE control tokens stay secret.** Per-run `LECE_CTL_TOKEN` is passed in memory; never log, print, or commit
  a token, and never send control requests to a client you did not start. `wait_state` is for waiting; screen
  evidence is still required to pass.
- **Optional overlay mod (`mods/overlay`) is never proof.** `r.setup_cmd()` runs commands through it for setup
  and teardown only. Never send Insert, Home, or F7–F10 while it is loaded; screenshots hide an open overlay
  first.
- **Fault injection & exception dialogs.** Breaking client files pops dialogs on screen — ask first, announce
  before doing it, and restore baseline afterward. The robot treats an exception window as a crash, saves it,
  closes it, and kills the client if it will not close.
- **A module that fails to build leaves old binaries in place.** Never run a stack after a failed build; fix the
  build first (the robot refuses to run on build errors).
- **Long robot loops (hundreds of rolls):** wait on the Gateway log (mark log size, poll every ~50 ms) rather
  than fixed screen sleeps; drop items straight from the cursor; OCR tooltips only every Nth use (and say so in
  the report); change area every ~25 uses so dropped items do not pile up.
- **Stopping early & interrupted runs.** Ctrl+C does not reach hidden runs — kill only your run's PID tree, stop
  its stack under your lock, and restore DB copies from the run dir. For interrupted runs, verify the old
  driver exited (correlate lock log, worktree, command lines, creation times, ports, and run dir — never PID
  alone), preserve DB + WAL/SHM + backup, mark incomplete runs `INVALID`, verify restore, then release the stale
  lock. Never release a live client's lock.
- **Saves before stopping.** Saves write only on area change, logout/disconnect, or clean Gateway exit.
  `live.ps1 -Stop` force-kills the Gateway. Always run `/goto 1_1_town` or return to character select before
  stopping any stack (instruct human testers to do the same).

## Build, Git, Worktree & Workspace Hygiene

- **Claim an issue before working on it.** Check that nobody is assigned and no open PR covers it
  (`python tracker/shortlist.py`, plus last comments and open PR searches). Comment to claim (with approval)
  before analysis, code, or a worktree. One issue per branch off the latest `origin/main`.
- **Bundle small fixes & respect open-PR limits.** Upstream Core limits open PRs per contributor (check its
  `CONTRIBUTING.md`). Collect small fixes onto one bundle branch (one commit per fix, `Closes #N` per fix in the
  body); split only when a change is large or unrelated. Other repos use one PR per item.
- **Upstream sync & watcher noise-filter continual improvement.** Give the tracker a GitHub token
  (`args.token` from `gh auth token` — 5000/hr vs. 60/hr unauthenticated; never commit it). When
  `tracker/sync.ps1` emits an `ALERT`, inspect the upstream commit, rebase and retest if overlapping, or
  drop/rescope if already fixed. Whenever a watcher notification wakes a turn with no actionable work (for
  example, non-actionable CI checks on other authors' PRs, bot churn, or label-only edits), tighten
  `tracker/filter-watch.mjs`, add a regression case to `tracker/test_filter.mjs`, and run it. Never drop real
  actionables (formal review requests, human comments on tracked items, merges, or CI failures on your own PRs).
- **One worktree per issue; keep the main checkout on `main`.** Create worktrees with `worktree/new.ps1` (no
  `Client` link) and point `Client` at an agent client via `robot/client-lock.ps1 take -Checkout <worktree>`.
  Remove worktrees only with `worktree/remove.ps1 -Path <worktree>`.
- **Windows Hyper-V excluded port awareness.** On Windows, Hyper-V/WSL2/WinNAT can reserve ephemeral TCP port
  ranges (`netsh interface ipv4 show excludedportrange protocol=tcp`), causing stacks launched with
  `-PortBase 0` to fail to bind. Launch hand checks with `live.ps1 -PortBase 0` and override only the specific
  blocked port(s) rather than shifting the whole stack blindly.
- **Junctions on `Mods`.** Building mods in a worktree whose `Mods` is a junction writes the main checkout's
  `Mods\Binaries`, which a running main Gateway hot-reloads.
- **MSBuild node reuse.** Always pass `-nodeReuse:false` (or set `$env:MSBUILDDISABLENODEREUSE=1`) to
  `dotnet build`/`dotnet test` so orphaned `MSBuild.dll` workers do not accumulate RAM.
- **Upstream Core `tests/` is maintainer-only.** Never commit changes under `tests/` in upstream Core PRs
  (keep contributor regression tests in a local untracked folder and note that they were run). Other repos
  follow their own `CONTRIBUTING.md`.
- **Commit only intended files; no `git stash` across worktrees.** All worktrees share one stash list — use a
  temp branch commit or patch file instead. Stage files explicitly (`git add <files>`), never `git add -A`,
  `git reset`, `git clean`, or force-push.
- **Memory-cap native test runs.** Run native test binaries (especially mutation runs) under a Windows Job Object
  memory cap and a timeout so a runaway binary cannot exhaust machine RAM.
- **Temp files & Frida cleanup.** Keep scratch files, dumps, backups, and previews in one agreed temp folder
  outside the repo and off the system drive when possible. Watch `%TEMP%\frida-*` if the system drive runs low
  (`robot/fakefocus.py` purges stale folders older than 30 min on attach).
- **Non-ASCII & UTF-8 safety.** Legacy Windows console code pages can garble non-ASCII text — read UTF-8 with
  Python or an editor tool, and write UTF-8 without BOM for GitHub text files.
- **Bot logins.** Create a character and press Play in the same `client_control.py --stdio` session; split
  across calls, the bridge forgets the pending create and the client hangs on loading.
- **Turn endings.** Start each turn ending with `DONE`, `BLOCKED: <what>`, `QUESTION: <what>`, or
  `PAUSED: <resume note>`. Release any held game client before ending the turn. Treat a result ending in
  "Next I'll ..." as a stall and resume it immediately; run `robot/idle-locks.ps1` periodically to flag stale
  locks.
