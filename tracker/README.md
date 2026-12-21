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

- **Task Scheduler / cron:** run `node tracker/run-watch.mjs` every 10 minutes and `sync.ps1` every 30 minutes; send
  the output wherever you like (a log file, a notification). Keep the watcher at 10 minutes or slower. Set
  `GITHUB_TOKEN` (e.g. `$env:GITHUB_TOKEN = gh auth token` in the scheduled script) so it gets 5000 API requests per
  hour instead of 60.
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
