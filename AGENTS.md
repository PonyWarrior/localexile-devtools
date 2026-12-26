# Working on LocalExile: practices and lessons learned

Advice for LocalExile contributors and the AI agents working for them. It complements the core repo's own
`AGENTS.md` and `CONTRIBUTING.md`; where they disagree, the core repo wins. Paths below are relative to this
repo; local settings live in `devtools.toml` (see `devtools.example.toml`).

Quick links: [PR review guide](review/AGENTS.md) | [Implementation prompt](review/prompts/_implementation.md) |
[Design challenge](review/prompts/_design-challenge.md) | [Diff review](review/prompts/_diff-review.md) |
[Hardening pass (H1–H11)](review/prompts/_hardening-pass.md) | [Review poster](review/post-review.py)

## Hard Guardrails

- **Never merge a PR without explicit current-turn approval.** Name the exact PR(s) and wait for direct approval
  before merging. Adjacent approval ("do both", "go ahead", "yes", or agreeing to a plan) never authorizes merging.
- **Public actions need human approval.** Issue claims, comments, reviews, issues, and PRs are public: draft them
  and wait for explicit approval before posting or opening.
- **Never delete through links or NTFS junctions.** Never run `Remove-Item -Recurse`, `rm -rf`, `rd /s`, or plain
  `git worktree remove` on any path that is or contains a link/junction, a game client, or server data. Unlink
  reparse points first (`cmd /c rmdir <link>`) and remove worktrees with `worktree/remove.ps1 -Path <worktree>`.
- **Never copy game clients.** Recursive copies follow `data\clients\<name>` junctions (tens of GB each). Use
  `robocopy /E /XJ /XD <src>\data\clients` and check for reparse points first.
- **Never drive your human's client.** Agents use dedicated agent client copies and locks via
  `robot/client-lock.ps1`. Never install builds, modify `Mods`/`Art`, or launch games on the human's client, and
  never take or break another owner's lock.
- **No `live.ps1 -Agent` in the main checkout.** It writes its port block to `data\stack.json`, breaking the next
  plain `live.ps1` login. Always use a worktree. (Recovery: stop the stack and delete `data\stack.json`.)
- **Keep published outputs free of private info.** Never paste account names, passwords, tokens, keys, or local
  machine paths into PRs, reviews, issues, or committed files.

## Workflow & Implementation

- **Reference lookup first.** Check repo `Agents/docs`, `Agents/status`, specs, and local references before
  guessing game mechanics.
- **Claim before coding.** Check that nobody is assigned and no open PR covers the issue (`tracker/shortlist.py`),
  then claim it (with approval) before writing code. Use one worktree per issue (`worktree/new.ps1`) off the
  latest `origin/main` and keep the main checkout on `main`.
- **Reproduce first, then write a failing test, then fix.** Keep changes surgical — make the smallest complete
  change that solves the task without refactoring unrelated code.
- **Trace callers and edge cases before editing.** Follow [`review/prompts/_implementation.md`](review/prompts/_implementation.md)
  to check callers, sibling paths, persistence, and failure/cancel/reload states. For complex changes (shared
  state, lifecycle, protocol, compatibility), run a pre-edit [`review/prompts/_design-challenge.md`](review/prompts/_design-challenge.md)
  with an independent reviewer.
- **Respect repo boundaries.** Upstream Core `tests/` is maintainer-only (keep contributor tests local and report
  the results) and open PR counts per contributor are capped (bundle small fixes when appropriate; check
  `CONTRIBUTING.md`).
- **Build & Git hygiene:**
  - Always pass `-nodeReuse:false` (or set `MSBUILDDISABLENODEREUSE=1`) to `dotnet build`/`dotnet test` so
    orphaned `MSBuild.dll` workers do not accumulate RAM.
  - Never run a stack after a failed module build (old binaries stay on disk).
  - Do not use `git stash` across worktrees (all worktrees share one stash list). Stage files explicitly
    (`git add <files>`), never `git add -A`, `git reset`, `git clean`, or unapproved force-push.
  - Watch `Mods` junctions: building mods in a worktree whose `Mods` is a junction writes into the main
    checkout's `Mods\Binaries`, which a running main Gateway hot-reloads.
  - On Windows, Hyper-V/WSL2 can reserve ephemeral TCP port ranges
    (`netsh interface ipv4 show excludedportrange protocol=tcp`); use `live.ps1 -PortBase 0` and override only the
    blocked port(s) instead of shifting the whole stack.
  - Write GitHub PR/review bodies as UTF-8 **without BOM** (Python or `[IO.File]::WriteAllText`, never PowerShell 5
    `Set-Content -Encoding utf8`) and post reviews or reply comments via `review/post-review.py` (`--comment` for
    PR replies) rather than inlining backticks in a shell.
- **Saves before stopping.** Saves write only on area change, logout/disconnect, or clean Gateway exit.
  `live.ps1 -Stop` force-kills the Gateway — always `/goto 1_1_town` or exit to character select before stopping.

## Verification & Adversarial Review

See [`review/AGENTS.md`](review/AGENTS.md) for the full self-review, PR-review, and post-review learning process.

- **Two-pass independent adversarial review before every push:** Run preflight checks (`checks/reviews/preflight.py`
  and `checks/hardening_warn.py`), then two fresh, read-only reviewers on the exact HEAD — a **Diff Review**
  ([`_diff-review.md`](review/prompts/_diff-review.md)) and a **claim-free Hardening Pass (H1–H11)**
  ([`_hardening-pass.md`](review/prompts/_hardening-pass.md)). Fix every valid issue and loop until a clean round
  finds `0` actionable issues (Round 2+ scopes to prior fixes + newly touched lines and callers).
- **Mandatory local scratch regression harness:** For async, state-machine, rollback, or persistence PRs, run a
  local scratch harness covering failure injection, rollback, and concurrency/unload boundaries before self-review.
- **Two-tier retrospective after maintainer feedback:** Run a **Standard** retrospective for minor findings; run an
  **Emergency** retrospective (root cause + prompt/tooling guard updates *before* fixing) when a review or CI check
  reports `>=1` Major, `>=2` Medium/Minor, or a repeat `CHANGES_REQUESTED` round.
- **Release & clean-checkout verification:** Run Release builds/tests (`-nodeReuse:false`), mark game-data tests
  with the repo's game-files-only attribute (CI has no game data), verify in a clean detached worktree when
  relevant, and mutation-check tests by confirming they fail without the fix.
- **Complete automated checks before human hand checks:** Verify edge cases automatically first, stage hand checks
  via `checks/hand/verify-hand.py` (which enforces F9 ShadowPlay Extreme Trace binary markers by default), and
  apply the 6-point Live & Visual Verification Checklist in [`review/AGENTS.md`](review/AGENTS.md) before opening a PR.
- **Combined-Surface & Matrix Verification:**
  - **Combined-surface live run:** Any feature sharing a host surface (passive/atlas tree, HUD, panel, overlay)
    must pass one live run with all coexisting features physically active simultaneously (never siloed-only runs).
  - **State × Modifier × Mode × Input matrix:** Use `robot/matrix_runner.py` instead of linear happy-path scripts;
    every escaped bug adds a matrix cell.
  - **Exhaustive catalog sweep:** Sweep 100% of catalog/DAT/PSG entries offline before live testing (never rely on
    one sample node).
  - **Stock-parity + audio/animation assertions:** When mirroring a stock PoE mechanic, compare side-by-side against
    stock behavior and assert sound (`assert_audio_fired`) + transient animation (`assert_animation_frames`) via
    `robot/live_session.py`.
  - **Pre-hand-check gate:** Run `python checks/hand/verify-hand.py <manifest> --precheck` (F9 markers, DLL SHA,
    plus `--matrix-report` / `--catalog-report` when provided) before asking the human to run a hand check.
- **Honest PR evidence:** Back every PR claim with exact-HEAD test/live evidence, state any remaining unknowns
  honestly, and do not list items as `untested` unless genuinely unreachable in-game.

## Robot Tests & Client Locks

- **Own-lock enforcement:** Always run with `--owner "<task>"` (or `ROBOT_LOCK_OWNER`). Kill only PIDs your run
  started (never `taskkill /im` or unowned `live.ps1 -Stop`), restore DBs/hashes, and release locks even on
  timeout or failure.
- **Play like a human:** Drive the client through player inputs and pass on on-screen evidence (OCR/screenshots),
  with `--ab` (steps needing the change must fail when off). Log lines diagnose failures and do not count as a pass.
- **Resource & audio hygiene:** Cap concurrent agent stacks by RAM (`stacks/loadtest.py`, `[robot] max_agent_stacks`),
  keep the 30 fps robot cap (`[robot] fps`), and keep robot audio muted on the user's headset (`robot/mute_pid.py`).
  Keep per-run `LECE_CTL_TOKEN` values out of logs and commits.
- **Interrupted runs:** Never release a lock until you verify the previous client/driver process has exited,
  restore the saved DB + WAL/SHM copies, and mark incomplete runs `INVALID`.
