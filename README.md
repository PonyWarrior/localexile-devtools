# LocalExile devtools

Testing and monitoring tools for [LocalExile](https://github.com/LocalExile/LocalExile) contributors:

- **Robot tester** (`robot/`): starts a stack from your checkout, drives a real, drawn game client in the background
  (it never takes your focus, mouse or keyboard), plays a scenario like a player would, checks the screen with OCR and
  writes a report with screenshots. Runs a scenario with your change on and off to prove the test sees it.
- **Stack monitor** (`stacks/`): a local web page showing every LocalExile stack on the machine (your checkout and its
  worktrees): port blocks, which servers answer, CPU/RAM/GPU per process, live client screenshots and FPS. Plus a load
  test that finds how many stacks your machine can run.
- **Tracker starter kit** (`tracker/`): an unassigned-issue shortlist, a watcher that reports new comments, reviews and
  CI results on your issues and PRs, and an upstream sync that warns when new commits touch your work branches.
- **[Contributor practices](AGENTS.md)** and a **[PR review guide](review/AGENTS.md)** for Core, ClientExtender
  and Mods. Use the guide before each push and after maintainers change your PR.

Works out of the box with one game client. Running several agents with their own client copies is optional (see
[Multi-client mode](#multi-client-mode-optional)).

## Requirements

- Windows 10/11 and a working LocalExile checkout that starts with `scripts\dev\live.ps1` (see the core repo's
  `CONTRIBUTING.md` and `Agents/GettingStarted.md`), with a local account and character. The example scenarios use
  dev chat commands such as `/goto`, which come from the `gm-commands` mod of
  [LocalExile-Mods](https://github.com/LocalExile/LocalExile-Mods): install it under your checkout's `Mods/`.
- Python 3.11+ and `pip install -r requirements.txt` (numpy, Pillow, psutil, frida). `frida` lets the robot type into
  the background client (`robot/fakefocus.py`); the core repo's `client_control.py` uses it too. Frida leaves a
  ~60 MB `%TEMP%\frida-<hash>` folder per attach; the robot deletes unused ones older than 30 minutes before each attach.
- Windows OCR for screen checks: built in, used through Windows PowerShell 5.1 (`powershell.exe`, not `pwsh`). It reads
  English by default and needs the English OCR language, which an English Windows has. Check in an elevated
  PowerShell with `Get-WindowsCapability -Online -Name Language.OCR*`; add it with
  `Add-WindowsCapability -Online -Name 'Language.OCR~~~en-US~0.0.1.0'`.
- Optional: `scipy` (only if your scenarios use `scipy.ndimage`), Node.js 18+ (tracker watcher), the GitHub CLI `gh`
  (tracker shortlist and fork sync), [PresentMon](https://github.com/GameTechDev/PresentMon) (FPS in the monitor and
  the load test's FPS floor), `nvidia-smi` (machine GPU/VRAM totals; per-process GPU memory works on any vendor).

## Quick start (one client)

```
git clone https://github.com/PonyWarrior/localexile-devtools
cd localexile-devtools
pip install -r requirements.txt
copy devtools.example.toml devtools.toml
```

Edit `devtools.toml`: set `[core] checkout` to your LocalExile checkout and `[game] account` / `character`; put the
password in the `LOCALEXILE_PASSWORD` environment variable (or `[game] password`). Then:

```
python devtools_config.py --check         # settings, checkout, client and account look right
python robot/robot.py self-test           # image matching and config helpers work (starts nothing)
python robot/auto_run.py inventory_ocr    # starts a stack + background client, runs the example, stops them
```

With [LocalExile-ClientExtender](https://github.com/LocalExile/LocalExile-ClientExtender) 1.5+ installed in the client,
the robot takes screenshots and sends input through LECE's local control plane (`[robot] backend = auto`, the
default; it falls back to window messages without it). See [robot/README.md](robot/README.md#backends). If the
optional [overlay mod](https://github.com/LocalExile/LocalExile-Mods/tree/main/mods/overlay) is loaded too, the robot
detects it and can use it for setup commands and failure diagnostics, and the monitor shows its drift and tick
numbers; see [robot/README.md](robot/README.md#optional-overlay-mod). Nothing needs it. Both backends, the fallback
and the overlay mod's detection were tested on a live client with LECE 1.4.1, 1.5.0 and 1.6.0 (what was and was not: the
robot README).

The robot starts its own servers on a free port block (`live.ps1 -Agent`) and its own client session (`robot`), stops exactly what it started, and puts `data\stack.json` back when it stops. It refuses to start
while a stack already runs in that checkout, so stop your own stack first, or point `[robot] checkout` at a `git worktree`
of your checkout to keep playing on the default ports meanwhile. It uses the same game client folder either way: don't
play while a robot runs. Reports land in `robot/runs/`.

## Writing a scenario

A scenario is a Python file in `robot/scenarios/` with a list of `STEPS`; each step does something (`do`) and checks the
screen until it passes or times out (`check`). Two examples ship with the repo; `robot/auto_run.py` documents every hook.

```python
from robot import has_text

def setup(r, v):
    r.chat("/goto 1_1_town")
    r.request({"command": "area:wait", "area": "1_1_town"})

STEPS = [
    dict(name="I opens the inventory", do=lambda r, v: r.key("I"),
         check=lambda r, v: has_text(r.ocr(), "INVENTORY"), timeout=10, shot=True),
    dict(name="Esc closes it", do=lambda r, v: r.key("Esc"),
         check=lambda r, v: not has_text(r.ocr(), "INVENTORY"), timeout=10, shot=True),
]
```

Two rules make robot results worth trusting:

1. **Play like a human.** Do things through the client as a player or tester would: keys, clicks on located UI,
   chat and GM commands typed into the chat box. Use control requests only to wait (`area:wait`) and to log in.
2. **Pass only on screen evidence.** A check passes when the screenshot shows the result: OCR text (`r.ocr(box=...)`),
   a match of a reference crop (`r.locate`), or a change in a small static region (`r.changed`). Logs help explain a
   failure, but a step that passes on a log line proves nothing a player would see.

Then run it with the change on and off (`--ab`, steps marked `expect_off=False` must fail when off). Details, gotchas
and how the background input works: [robot/README.md](robot/README.md).

## Stack monitor

```
python stacks/monitor.py            # or stacks\monitor.cmd [port]; port from [monitor] port (default 8765)
```

Open <http://127.0.0.1:8765/>. It finds your checkout, all its `git worktree`s and any `[core] extra_checkouts`, and
shows each running stack as a tile: its port block and which servers answer, GameServer processes and session clients
(CPU, memory, commit, GPU), a live screenshot of each client window every 2 s, FPS and 1 % lows when PresentMon is
configured, machine totals, and robot runs in progress. Robot clients with the optional overlay mod also show its
position drift, server tick and packets/s (from a file the robot writes; packets/s is usually the value from connect time). It is read-only (starts and stops nothing) and listens on
127.0.0.1 only, since it shows screenshots of your game windows.

![Stack monitor web UI showing five running stacks](docs/stack-monitor.jpg)

**Load test:** with the monitor running, `python stacks/loadtest.py --max 6` adds one full stack + logged-in robot
client at a time (in throwaway worktrees next to your checkout, sharing your client folder), measures FPS, RAM, commit
charge and VRAM, stops at the first sign of trouble, then stops everything it started. Use the verdict for
`[robot] max_agent_stacks` (its own instances ignore that cap). Without PresentMon the FPS floor is skipped. The
worktrees (`<checkout>-loadtest\lt-NN`, detached at `origin/main`, so your checkout needs `origin` with `main`) stay for
the next run; remove one only with `worktree/remove.ps1 -Path <wt>` (see [Worktrees](#worktrees)).
Don't play while it runs; it refuses to run in multi-client mode.

## Tracker starter kit

The tracker keeps you up to date on LocalExile's GitHub without reading every notification. It has three parts:

- **Shortlist** (`shortlist.py`): finds work to pick up. It lists the open issues of the main repo that nobody is
  assigned to and that no open PR mentions yet, and writes them to `tracker/shortlist.md`.
- **Watcher** (`run-watch.mjs`): tells you what happened on your own issues and PRs since its last run, meaning the
  ones you opened, are assigned to, were mentioned in, commented on or reviewed. That covers new comments, reviews,
  code comments, label and assignee changes, closes and merges, and CI results. The first run only records the
  current state and prints nothing.
- **Upstream sync** (`sync.ps1`): keeps `main` current (your fork on GitHub, if set, and the `main` ref of your local
  checkout) and prints an `ALERT` when a new upstream commit touches a file your local work branches change or mentions
  their issue number. That tells you which branch to rebase or re-test. It never touches your working tree or the
  branch you have checked out.

Run them by hand, or on a schedule (every 10 minutes for the watcher, 30 for the sync) so the output goes to a log,
a notification or your agent's session. All three only read and report: nothing is posted, claimed or pushed for you.

Set `[tracker] github_user` (and optionally `fork`), then see [tracker/README.md](tracker/README.md) for settings,
scheduling and requirements:

```
python tracker/shortlist.py                              # open, unassigned, PR-less issues -> tracker/shortlist.md
node tracker/run-watch.mjs                               # what changed on your issues/PRs since the last run
powershell -ExecutionPolicy Bypass -File tracker/sync.ps1   # fork + local main sync, ALERTs for your branches
```

## Multi-client mode (optional)

For several AI agents testing at once on one machine: give each agent its own copy of the game client, so no agent
ever drives the client you play on and two agents never share one. In `devtools.toml`:

```toml
[clients]
lock = true
user = "D:/Games/LocalExile Client"          # yours; robots refuse it

[clients.agents]
A = "D:/Games/LocalExile Client A"
B = "D:/Games/LocalExile Client B"
```

An agent takes a client for its worktree, runs, and releases it:

```
powershell -File robot/client-lock.ps1 take -Owner fix-123 -Checkout <worktree>
python robot/auto_run.py my_scenario --owner fix-123
powershell -File robot/client-lock.ps1 release -Owner fix-123
```

The robot then refuses to start or send any input unless `<checkout>\Client` is an agent client whose lock the owner
holds, stops only the processes it started, and caps concurrent robot stacks at `[robot] max_agent_stacks`.

A second `take` by the same owner reuses the client it already holds. Files you can drop in `[clients] lock_dir`:
`client-max.txt` (a number: at most that many agent clients held at once, e.g. when RAM runs short),
`client-reserve.txt` (an owner name: that owner gets the next free client), `robots-paused.flag` (no agent takes
while it exists). Every take/release is logged to `client-lock.log` there. `powershell -File robot/idle-locks.ps1
[-Minutes 30]` lists agent clients held that long with no game running on them (an agent that stopped while holding
one); run it periodically from whatever supervises your agents.
More in [robot/README.md](robot/README.md#multi-client-mode-optional).

## Worktrees

One worktree per issue, created and removed by script:

```
powershell -File worktree/new.ps1 -Issue 123 -Slug crash-on-login [-Prefix fix] [-Root <dir>]
powershell -File worktree/remove.ps1 -Path <worktree> [-DeleteBranch]
```

`new.ps1` makes `<root>\123-crash-on-login` (default root `<checkout>-worktrees` next to `[core] checkout`) on branch
`fix/123-crash-on-login` from the latest `origin/main`, copies `Mods`, `data` (minus per-checkout state such as
`data\clients` and `data\stack.json`) and `Config` without following junctions, links `Tools\ooz\node_modules` to
the main checkout's (`extract-data.ps1`, which `live.ps1` runs when the worktree's data is stale, and level generation
need ooz-wasm; run `npm install` in the main checkout's `Tools\ooz` once), and does not link or copy `Client`: take an
agent client with `client-lock.ps1 take -Checkout <worktree>`. `remove.ps1` refuses while something runs from the
worktree or its `Client` is a locked agent client, stops its stack, unlinks every junction and symlink inside it, and
only then removes it. Never remove a worktree with a plain `git worktree remove` or `Remove-Item -Recurse`: through a
`Client` junction they delete the game client.

## Configuration

All settings live in `devtools.toml` (git-ignored); `devtools.example.toml` documents every key. `python
devtools_config.py --json` prints the resolved settings as JSON (password masked) (that is how the PowerShell and Node scripts read them).
`LOCALEXILE_DEVTOOLS_CONFIG` points at another settings file. Environment overrides: `ROBOT_CHECKOUT`, `ROBOT_CHECKOUT_<VARIANT>` (e.g. `ROBOT_CHECKOUT_OFF`: the checkout
`auto_run.py` uses for that variant, over the scenario's `CHECKOUT`), `ROBOT_FPS`,
`ROBOT_LOCK_OWNER`, `ROBOT_MAX_AGENT_STACKS`, `ROBOT_BACKEND`, `PYTHON` (interpreter used by the `.ps1`/`.mjs`/`.cmd` scripts).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE)
