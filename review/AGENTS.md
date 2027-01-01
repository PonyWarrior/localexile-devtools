# Reviewing a LocalExile pull request

Use this file as a checklist or give it to a reviewer in the target checkout. Read that repository's
`AGENTS.md`, contribution guide, PR template and CI workflows first. They take precedence. No particular
agent, robot or private scripts are required. Keep working notes outside the patch. Agents need permission
to publish feedback or push changes. Never merge without explicit approval for that PR.

Reusable prompt templates live under `review/prompts/`:

- [`_implementation.md`](prompts/_implementation.md) — implementation pre-submit checklist.
- [`_design-challenge.md`](prompts/_design-challenge.md) — pre-edit design challenge for complex changes.
- [`_diff-review.md`](prompts/_diff-review.md) — independent diff review and Round 2+ delta pass.
- [`_hardening-pass.md`](prompts/_hardening-pass.md) — claim-free hardening pass (H1–H11) and domain probes.

Use [`post-review.py`](post-review.py) to post or update GitHub PR reviews (or PR reply comments with
`--comment` / `--comment-id`) from UTF-8 body files without BOM. It rejects replacement/control characters,
forbids `Non-blocking` headings everywhere and `Optional`/`Required`/`Follow-up`/`Adjacent`/`Blocking`
headings in `APPROVE` reviews, checks cited `--repo-dir` C# paths, validates rendered HTML through GitHub's
`POST /markdown` GFM preview gate ([`checks/reviews/gh_markdown_check.py`](../checks/reviews/gh_markdown_check.py))
to catch accidental `#N` auto-links, verifies the PR is open on the exact reviewed head SHA for reviews, and
checks read-back parity. For plain PR/issue comments or PR body edits, use
[`checks/reviews/gh-comment.py`](../checks/reviews/gh-comment.py).

Run [`checks/hardening_warn.py`](../checks/hardening_warn.py),
[`checks/reviews/preflight.py`](../checks/reviews/preflight.py), and
[`checks/check-procedures.py`](../checks/check-procedures.py) before dispatching reviewers; answer every
`WARN` hit in the review's `## Hardening` section.

## Before every push, repeat adversarial review until a full round finds nothing to fix

**Keep the work local until a fresh round finds zero actionable issues and all required pre-push checks
pass on that exact commit.** This applies to the first push, opening a PR and every update. There is no
limit on rounds. A round that found a valid issue cannot become the final round by fixing it.

1. **Verify.** Pin the current target and your candidate commit. Run sections 1 and 2.
2. **Try to break it.** Run both passes in section 3 from scratch against the entire proposed change
   (Round 1). Look for counterexamples beyond the last bug. Keep earlier findings out of the fresh
   reviewers' prompts. On **Round 2+ (after fixes)**, scope both passes to verifying prior findings are
   closed and checking newly touched lines plus direct callers for regressions (restart full Round 1 only
   after a rebase altering touched files or a major design rewrite).
3. **Investigate.** After both reports arrive, compare them with prior findings. Reconcile any disagreement
   between the diff pass and hardening pass directly against `git show <HEAD>:<path>`, spot-check every
   Blocking/Major finding's exact file path, symbol name, and quoted code line verbatim before publishing,
   and carry forward a concise **Verified Invariants** list into Round 2+ passes so later rounds do not
   re-flag verified guards or reverse prior guidance. Use section 4 to check each claim. Count every valid
   issue, including minor defects, nits and missing required evidence. Never downgrade real defects
   (unmodded hot-path allocations/regressions, hooks/callbacks inside locks or `Saves.Atomically`,
   `ConditionalWeakTable` strong key-ref cycles, missing `IsFinite` guards) to non-blocking notes or
   footnotes. If a finding is mistaken, record the evidence. An unanswered question
   stays open.
4. **Fix and repeat.** Fix every valid issue, add regression coverage where applicable, commit locally
   and return to step 1. Restart after any change, including an amend, rebase or maintainer-requested fix.
5. **Publish only after a clean round.** Confirm the reviewed and tested commit is still the one you
   intend to push. If a required check is blocked, report the gap and hold the push.

For example, round 1 finds a lost reward. Round 2 confirms the fix but finds that retrying pays twice.
Fix that too. Round 3 can be the final round only if the full review finds nothing actionable and
verification passes. If it finds even a documentation error, fix it and run round 4.

**For an agent working on your own branch**, replace the placeholders and give it this task.

> Review my branch against <target ref> for <issue or acceptance criteria>. Follow the loop above.
> Run both section 3 passes independently each round. Fix valid findings within scope and repeat the
> full review until a fresh round finds zero actionable issues and verification passes. If blocked,
> tell me what remains. Report each round's commit, findings, fixes and test results. Do not push,
> post or merge. Apply section 5 to later feedback and repeat the loop before any update.

## 1. Pin the change

Confirm the issue, claim, target repository and branch. Search open PRs for the same behaviour and shared
files. Agree on the expected outcome and what must stay unchanged. Write down the smallest failing example.

Run from the target repository. Replace `upstream/main` with the actual PR target, especially on a fork.
For someone else's PR, first check out its exact head in a clean checkout.

```sh
git fetch upstream main
git status --short
git rev-parse upstream/main HEAD
git merge-base upstream/main HEAD
git log --oneline upstream/main..HEAD
git diff --stat upstream/main...HEAD
git diff --check upstream/main...HEAD
git diff upstream/main...HEAD
```

Record the target, merge base and head SHAs. Account for untracked and uncommitted files separately.
As author, update your branch against the latest target before final testing. As reviewer, leave the branch
untouched and report any drift that affects the result.
If a test depends on a local file, repeat it from a clean checkout. For overlapping PRs, check both merge
order and behaviour together. A clean textual merge can still apply the same bonus twice.

## 2. Review your own work

1. Follow each changed rule from input through validation, mutation, persistence and client output.
   Find all callers and sibling implementations. Compare panel and hit, player and proxy, online and
   offline, initial entry and replay. Explain any intentional difference.
2. Compare the whole diff with the issue. Remove unrelated edits. Check module boundaries, public callers,
   registration, defaults, documentation, status entries and obsolete claims. Search for the old behaviour
   by stat, opcode or identifier as well as by method name.
3. Make the regression check fail on the base for the expected reason and pass on the head with the same
   fixture. For a feature, compare disabled and enabled states. Check an unaffected case too. An unrelated
   setup failure invalidates the comparison. For random outcomes, inspect eligibility, boundaries and
   weights, then compare seeded distributions. Record the seed, sample size and expected result.
4. Run the target's Release build, tests, hygiene and documentation checks. Investigate failures against
   the same baseline. Record skipped tests and why. Distinguish a helper probe from a production caller
   test and a server packet from a visible client result.

| Target | Checks to start with |
| --- | --- |
| [Core](https://github.com/LocalExile/LocalExile/blob/main/Agents/docs/dev/review-checklist.md) | Run `dotnet test GameServer.slnx -c Release`. Keep contributor tests local per Core policy. Use the documented live launcher. For a display fix, exercise the actual skill and compare the drawn value with the applied result. |
| [ClientExtender](https://github.com/LocalExile/LocalExile-ClientExtender#readme) | Run `dotnet test NativeMods.slnx -c Release` and the documented CMake/CTest checks for native changes. Exercise each claimed build and platform. Check malformed packages, failed installation and rollback. |
| [Mods](https://github.com/LocalExile/LocalExile-Mods/blob/main/AGENTS.md) | Build and load against the advertised releases. Check manifest and dependencies. Enable, reload and disable during use, then re-enter with a second player. Check the stock state returns. |

Use an isolated offline test client and disposable saves. Capture the build, setup, precise inputs and
before/after observations. Test a cold relog for saved state. For async, state-machine, rollback, or
persistence PRs, run a **mandatory local scratch regression harness** covering boundary failures, rollback,
and unload/concurrency before self-review.

Before proposing a hand check, verify adversarial UI and lifecycle flows (cancel modals, repeated open/close,
retry/error states) — never happy-path-only — and verify that staged binaries or databases match the exact
reviewed commit. Hand checks run through [`checks/hand/verify-hand.py`](../checks/hand/verify-hand.py) require
F9 ShadowPlay Extreme Trace (`trace_shadowplay.enabled = true` and verified binary markers in
`LocalExile.ClientHost.dll`; `--allow-no-trace` is an explicit override only).

Apply this **6-point Live & Visual Verification Checklist** to live/UI PRs:

1. **Reverse lifecycles:** exercise add/enable/open *and* remove/disable/close/unload/cancel paths.
2. **Secondary/aggregate UI panels:** inspect totals, tooltips, summaries, and character/party panels, not only the primary widget.
3. **Stock-UX regression on mutated controls:** verify unmodified behavior on controls sharing the hook/layout.
4. **Before/after inner-icon parity:** visually compare item/skill/node icons and overlays against baseline screenshots.
5. **No log-only relog pass:** confirm persisted state on-screen after cold relog, not only from log lines.
6. **Separate proof-layer rows:** report persisted, transmitted (wire/log), and displayed (screen) results on separate rows.

Have someone repeat the player steps by hand. If required evidence is missing, hold the push. Keep any
existing PR in draft until verification passes.

## 3. Get two independent passes

Use fresh reviewers or separate agent sessions. Give both the pinned revisions and applicable repository
rules. Keep them read-only. Collect both reports before sharing findings. If working alone, run the passes
separately and disclose that the review was self-only.

**Standards and specification prompt**

> Read the issue, proposed PR description and complete diff. Report repository rule violations separately from
> behaviour gaps. Trace every claim to a caller and a test or observation. Find missing cases, conflicting
> changes and documentation drift. Quote the relevant requirement and give a reproducible counterexample.

**Independent hardening prompt**

> Start from the code without the author's explanation, PR text, test conclusions or earlier reviews.
> Read whole changed methods, callers and siblings. For each method, work through H1–H11. Try to break it
> with a concrete input or event order. Report each key with finding numbers, evidence checked, or a specific
> reason it does not apply. Separate observed failures from predictions. Do not edit or post.

| Key | What to try |
| --- | --- |
| H1 Inputs | Missing versus zero, duplicates after normalization, malformed files, negative and huge counts, NaN and infinity. Bound work before allocation. Prove every loop advances. |
| H2 State | Full inventory, invalid item, dead target, cancel, retry and reconnect. Can a failed operation spend twice, lose an item or reroll a reward? |
| H3 Delayed work | Leave or change area during each await, timer or queued action. Reuse an ID. Verify the original session, instance and entity before committing. |
| H4 Co-op | Let the initiator leave while a peer stays. Join late. Check ownership, visibility, reward attribution and replay for each player. |
| H5 Failure | Fail a callback, send, write or spawn halfway through. Verify other recipients still get updates and partial state is rolled back or safely completed. |
| H6 Compatibility | Load an already compiled consumer. Preserve fields, overloads, constants and wire formats. Adding an optional argument or adding `volatile` to a public field (`modreq(IsVolatile)`) breaks existing binaries; use overloads or `Volatile.Read`/`Volatile.Write`. |
| H7 Reload | Reload twice with effects active. Check delegates, timers, caches, spawned objects and replay records. One operation must still fire once. |
| H8 Concurrency | Reverse completion order. Check lock ordering, calls out under locks and stale snapshots. Revalidate at commit and keep one consistent configuration per operation. |
| H9 Wiring | Verify registration, opt-in and league scope, packet order, client interpretation, stock fallback and every alternative entry path. |
| H10 Platforms | Check case-sensitive paths, encodings, locale, native boundaries and unsupported builds. Confirm failures leave prior data usable. |
| H11 Cost and hygiene | Look for repeated scans, allocations per tick, unbounded logs and unused helpers. Measure hot paths. Check external consumers before deleting public API. |

## 4. Resolve and verify

For each finding record severity, file and line, trigger, expected and actual result, impact, proposed fix
and regression check. Reproduce it or trace its reachability. Distinguish existing behaviour from a new
regression. Combine duplicates. Explain rejected findings with evidence. Fix the shared cause and check
other callers. For each pass, record how many valid issues it found and how many remain open. Closing
the last valid issue starts the next round. Preserve earlier results so the final clean round is visible.

Use this short evidence block in the repository's PR template. Redact personal paths, accounts and secrets.

```text
Issue and expected behaviour:
Target / merge base / tested head:
Reproduction and unchanged control:
Base or disabled result / head or enabled result:
Release commands, results, skips and reasons:
Client build, exact steps and observations:
Review rounds (commit, findings per pass, fixes and retests, final clean round):
Dependencies, remaining unknowns and verification gaps:
```

**When reviewing someone else's PR**, confirm the PR is still open and its head matches the tested commit
before posting. Query `mergeable,mergeStateStatus,maintainerCanModify` right before publishing (re-query
once after 2–3 s if `UNKNOWN`). If a PR is code-clean (`0` findings) but conflicting:

- **Trivial conflict, not stacked on an unmerged base PR, and pushable** (same-repo branch or
  `maintainerCanModify == true`): rebase/resolve in a clean worktree, verify Release build + tests
  (`-nodeReuse:false`), push with `--force-with-lease`, wait for CI green + `MERGEABLE`, then `APPROVE`
  and add `Ready To Merge`.
- **Stacked on an unmerged base PR, non-trivial semantic conflict, or unpushable:** do not `APPROVE` yet —
  request changes, keep `BLOCKED`, note code review passed on `<sha>`, and dismiss any stale `APPROVED`
  review on the now-conflicting PR.

Verify fork `pull_request` CI runs (`action_required`) are safe to execute, approve them, and confirm
success before applying `Ready To Merge`. Give the author one
consolidated review via [`post-review.py`](post-review.py) (never inline backticked markdown in a shell
command that can corrupt escapes).

Split reviews with findings into two explicit sections:

1. **`### Required Changes (In Scope)`** — defects introduced, regressed, or left incomplete by the PR's diff,
   or pre-existing bugs that prevent the PR's stated change from working. Never soften real in-scope defects
   into optional notes.
2. **`### Optional / Adjacent Issues Found (Out of Scope)`** — source-verified pre-existing defects in
   surrounding code that the PR did not introduce, regress, or depend on (same proof bar: exact `file:line`,
   callee proof, concrete trigger/impact). Explicitly ask the contributor to reply on each item (include in
   this PR or defer to a tracking issue) before clearing `BLOCKED`.

Do not append non-blocking note footers — every item is either a numbered Required/Adjacent finding or
omitted. If any Required or Adjacent item is open, request changes explicitly and keep `BLOCKED`.
Never use `APPROVE` alongside `Optional`, `Adjacent`, `Required`, `Follow-up`, or `Blocking` finding
sections (`post-review.py` enforces this). Clearing
the block requires both fixing Required items and an explicit contributor decision on each Adjacent item
(file tracking issues for deferred items and link them so they are not re-blocked).
Reserve approval and any ready label for a verified head with passing checks, no conflicts, unresolved
threads or remaining requests. Follow local permissions for labels. Re-review when explicitly requested.

## 5. Learn from PRs you own

Save your last submitted SHA and evidence. Follow the PR's **Conversation**, **Files changed** and **Commits**
through merge. Read review comments, bot warnings and maintainer commits, including edits made without a
comment. Check the landed result even if the PR was approved.

**Two-tier sequential retrospective gate:** whenever a maintainer review (or CI/hygiene check) catches real
defects on a PR that already passed your own diff review and hardening pass, run the retrospective **first**
and update the prompt templates (`review/prompts/_implementation.md`, `_diff-review.md`, `_hardening-pass.md`)
**before** dispatching any fix pass. Never run the retrospective and fixes in parallel, or the fix pass will
repeat the missed assumptions.

- **Standard retrospective:** single Minor or isolated doc/hygiene gap — fold the lesson into the checklist/prompt
  and add a focused regression check.
- **Emergency retrospective:** triggered by `>=1` Major, `>=2` Medium/Minor, or a repeat `CHANGES_REQUESTED`
  round — halt fixing, document the root cause and missed guard, tighten automated checks (`preflight.py`,
  `hardening_warn.py`, or harness assertions) plus all three prompt templates, then resume fixing.

**Lightweight self-review feedback loop:** whenever your own Round 1/2 diff review or hardening pass catches
a *new*, generalizable `Major`/`Minor` defect pattern not yet covered by `_implementation.md`, fold a single
concise rule into `_implementation.md` (and `_diff-review.md` if applicable) before the next fix pass. Skip
one-off typos and repo-specific quirks.

1. For each request, identify the missed assumption and which check should have caught it. Add a failing
   example, fix sibling paths and repeat the full loop before pushing. Reply with the fixing SHA and
   retest result. Request another review when all feedback is accounted for.
2. Inspect each maintainer patch with `git show <commit>`. For a normal merge compare your submitted head
   with the final PR head. For a squash or rebase compare the landed patch against its own parent or base
   with your submitted diff. Separate unrelated upstream changes. Preserve maintainer edits.
3. Turn each repeatable lesson into a focused regression case and a question in the relevant checklist,
   scenario or review prompt. Search your other open PRs for the same pattern. Verify the new check would
   have caught the original miss. Keep project-specific details in local notes.

Keep a short record for each lesson. Include the PR and review or commit link, missed assumption, affected
paths, new check, before/after result and other PRs examined. Read these notes before reviewing related work.

Example lesson: a maintainer made a reload remove spawned enemies from replay as well as the live roster.
The original test watched only the initiating player. Add an H4/H7 check that disables the mod with a peer
present, then joins late and verifies both players see no leftover enemies.
