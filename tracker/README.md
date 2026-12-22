# Issue/PR tracker starter kit

Three small scripts to keep up with your LocalExile issues and pull requests. Set `[tracker]` (and `[core] checkout`
for the sync) in `devtools.toml` first:

```toml
[tracker]
github_user = "your-github-login"
org = "LocalExile"
main_repo = "LocalExile/LocalExile"
fork = "your-github-login/LocalExile"   # optional, for sync.ps1
```

| Script | What it does | Needs |
|---|---|---|
| `shortlist.py` | Writes `tracker/shortlist.md`: open issues of `main_repo` with no assignee and no open PR mentioning them. | Python, `gh` logged in |
| `watch.js` + `run-watch.mjs` | Reports what changed on every issue/PR in `org` that involves you (authored, assigned, mentioned, commented, reviewed): new comments, reviews, code comments, labels, assignees, state, CI checks, merges. Prints nothing on the first run. | Node 18+ (no packages); unauthenticated GitHub API |
| `sync.ps1` | Fast-forwards your fork's `main` on GitHub (if `fork` is set) and the local `main` ref of your core checkout, then prints `ALERT` lines for new upstream commits that touch files of a local work branch or mention its issue number. Never touches your working tree or checked-out branch. | Windows PowerShell, git, `gh` for the fork |

Use `[tracker] watch_repos` (automation argument `watchRepos`) to follow every item in selected repositories.
The involvement search and this separate search each cover up to 100 results. Overlapping items are checked once.

When your tracked PR merges, the watcher lists other authors from the first 100 commits and suggests a diff from
your last listed commit to the merge. For seven days it checks up to 50 recent default-branch commits about hourly
when the budget permits. Mentions of the PR number by other authors are leads for review, not proof of a fix.

Automation runs compact item records into arrays to save space. Both runners accept older object records.

State lives next to the scripts (`watch-state.json`, `sync-state.json`, `shortlist.md`) and is git-ignored.

## Run by hand

```
python tracker/shortlist.py
node tracker/run-watch.mjs
powershell -ExecutionPolicy Bypass -File tracker/sync.ps1
```

Keep `sync-alerts.py` beside `sync.ps1`. It reads the upstream commit range once for all branches.
If the scan fails, the next run retries from the previous checkpoint.

`sync.ps1` assumes the core checkout's `origin` remote is the main repo and links branches to issues by name
(`<type>/<issue>-<slug>`, e.g. `fix/123-crash`).

## Schedule it

- **Windows Task Scheduler (hidden — no console popup or focus steal):** invoking `node.exe` directly from a
  Scheduled Task in your interactive session pops up a foreground console window every trigger. Launch it through
  `wscript.exe` (a Windows GUI-subsystem binary) with [`run-watch-hidden.vbs`](run-watch-hidden.vbs) instead;
  `run-watch.mjs` passes `windowsHide: true` to its child processes and automatically falls back to `gh auth token`
  when `GITHUB_TOKEN` is unset:

  ```powershell
  $trackerDir = "C:\path\to\localexile-devtools\tracker"
  $action = New-ScheduledTaskAction -Execute "wscript.exe" `
    -Argument "//B //Nologo `"$trackerDir\run-watch-hidden.vbs`" `"$trackerDir\watch.log`"" `
    -WorkingDirectory $trackerDir
  $trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes 15)
  $settings = New-ScheduledTaskSettingsSet -Hidden -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 5)
  Register-ScheduledTask -TaskName "LocalExile-GitHub-Watcher" `
    -Action $action -Trigger $trigger -Settings $settings
  ```

  On Linux/macOS, schedule `node tracker/run-watch.mjs` via `cron` every 10–15 minutes and `sync.ps1` every 30
  minutes. Keep the watcher at 10 minutes or slower.
- **T3 Code scheduled task (no Windows Task Scheduler needed):** create an interval scheduled task (`schedule_task`,
  e.g. `everyMs: 900000` for 15 minutes). Two patterns work well:
  - **Quiet background poller (`bindToCurrentThread: false`, `freshSession: true`):** runs a tiny fresh session every
    15 minutes that executes `node tracker/run-watch.mjs` (or a thin wrapper calling `t3 thread send <target-thread-id> -`
    only when output is non-empty). Your main working thread is only woken when something actually changed, and T3 runs
    the command hidden with zero console window.
    - **Windows / git-project note:** pass `projectId` of T3's built-in non-git **"No project"** (`~/.t3/scratch`,
      discoverable via `t3_project_list`) rather than a git-backed workspace project. With `bindToCurrentThread: false`,
      T3 provisions a git worktree for git projects even when `defaultThreadEnvMode` is `local`, which fails on Windows
      (`PermissionDenied: FileSystem.symlink`) if the workspace contains symlinks and Developer Mode is off. Once the
      watcher thread is created, you can also pin it to a lightweight model via `t3_thread_configure`.
  - **Direct bound thread (`bindToCurrentThread: true`):** runs `node tracker/run-watch.mjs` directly inside the
    bound thread and reports changes inline (simpler, but adds a turn to the bound thread on every interval).
- **OpenCode automations:** create a Code Mode automation whose body is the contents of `watch.js`, with
  `args: { user: "<login>", org: "LocalExile", mainRepo: "LocalExile/LocalExile" }` (add `extraRepos: ["owner/repo"]` for repos outside the org; from a shell
  that is `[tracker] extra_repos`). When it returns `send`, the
  prompt goes to your agent session, which can read the items and draft replies. To also forward `sync.ps1` alerts,
  run `sync.ps1` in a second automation and pass its name as `args.syncAutomation`. To change the code later without
  losing state, pass the old state as `args.seed` (it is used only if it has `.items`). OpenCode's automation runner
  stopped Code Mode runs at 30 s in our use (December 2026) and then saved no state, so a run checks items for at most
  `args.budgetMs` (default 18000 ms; `run-watch.mjs` has no limit) and the next run checks the rest first. A run that
  deferred items says how many only when it also has changes to report. `node tracker/test_watch.mjs` checks this
  offline.
- **Pass a token.** Without one the watcher uses the unauthenticated GitHub API, 60 requests per hour per IP; with a
  few dozen tracked items that runs out, every run fails with `403 API rate limit exceeded`, and since a failed run
  saves no state the next run starts from the same point and fails again: it never recovers by itself. Add the output
  of `gh auth token` (read-only scopes are enough) as `args.token` when you create the automation, e.g.
  `args: { user: "<login>", seed: <old state>, token: "<output of gh auth token>" }`. The token is sent only to
  api.github.com as an `Authorization: Bearer` header and is stored locally in the automation's settings. Never commit
  it or paste it into a file in this repo, an issue or a PR.

The watcher only reports; it never posts. Anything public (claims, comments, PRs) stays your decision.
