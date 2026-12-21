# Robot tester (drawn LocalExile client)

Drives a real, drawn LocalExile client in the background (it never takes your focus, mouse or keyboard), checks what
is on screen, and writes a report.

The stack and client run from the scenario's checkout (`[robot] checkout`, default `[core] checkout`):
servers via `scripts\dev\live.ps1 -Agent -NoClient` on the checkout's own free port block (recorded in
`data\stack.json`, which the robot puts back as it was when it stops), client session `robot`, client logs in
`data\clients\robot\`. The client gets `robot/robot_Config.ini` as its settings seed:
only what the robot relies on (1600x900 windowed DirectX 12, no vsync, the frame cap keys, tutorials off, sound off);
everything else, keybinds included, stays at the client's defaults, which the scenarios assume. The core repo's
`live.ps1` starts the session's settings file over from the seed on every start (minus `[LOGIN]`), so an older session
keeps nothing from earlier runs. It logs in with `[game] account` /
password / `character`. Clients are capped to `[robot] fps` (default 30) in and out of focus; set `ROBOT_FPS=<n>`
(0 = uncapped) or `Robot.start(fps=...)` for a test that needs another rate.
Use `ROBOT_CONFIG=vsync=On;resolution_width=1600` to override existing settings in the session copy.
The frame cap takes precedence.

On LECE builds supporting render throttling, `ROBOT_MODE=1` requests a frame every 500 ms and 33 ms idle sleep.
Explicit `LECE_RENDER_INTERVAL_MS` and `LECE_IDLE_SLEEP_MS` values take precedence. When the native log confirms
throttling, `report.json` records the interval as `render_ms` and screenshots wait that interval plus 50 ms.
For timing or animation tests set `FULL_RENDER = True` in the scenario or `ROBOT_FULL_RENDER=1` in the environment
to clear both settings. The default does not request throttling.

A robot and your own stack on the default ports can run at the same time only from different checkouts (e.g. the robot
on a `git worktree`): `start()` refuses while any stack, yours or another robot's, runs in its checkout.

## Run

```
python robot/auto_run.py inventory_ocr                 # exit 0 pass / 1 fail / 2 setup / 3 crash
python robot/auto_run.py my_mod --variant off          # feature disabled: steps marked expect_off=False must fail
python robot/auto_run.py my_mod --ab                   # "on" + the scenario's VARIANTS; at once when each has its own
                                                       # checkout, else one after another (--serial / PARALLEL = False)
python robot/auto_run.py my_mod --only 3,4 --keep-going
```

Reports: `[robot] runs_dir/<time>-<scenario>-<variant>/report.json`, `run.log`, a PNG + 640 px JPG per step with
`shot=True` (and on failure).

A client exception message box (e.g. "Exception: Buffer Underflow") ends the run as a crash (exit 3): the robot saves
it as `exception-window.png`, logs its text, closes it and kills the client if it will not close, so no dialog is left
on your screen. `python robot/selftest_exception.py` checks this with a dummy message box (no game needed; it shows two
small message boxes for a few seconds).

Manual poking: `python robot/robot.py up --hold 1500` (as a background shell; logs in the `[game]` character), then
from other shells `robot.py shot|key|type|chat|click-ref|locate|raw|req ...` (they attach only to the `Game.patched.exe` running
from `<checkout>\Client`). Offline: `robot.py ocr <shot.png> [x y w h]`, `robot.py locate <ref> <shot.png>`,
`robot.py crop <shot.png> x y w h <name>`, `robot.py self-test` (checks setup without starting anything).

## Writing a scenario

See the docstring at the top of `auto_run.py` and the two examples in `scenarios/`:

- `inventory_ocr.py`: press I, OCR finds INVENTORY; press Esc, it is gone.
- `area_cycle.py`: town, hideout and character select round trips; the client must stay alive, drawn and not frozen,
  and the character list must show the character's name.

Rules that keep robot tests honest:

- **Play like a human.** Act only through the client: keys (`r.key`), clicks (`r.click_ref(ref, offset=...)`, offsets from a located reference crop; `r.hover(x, y)` to move the pointer;
  `r.ctrl_click_ref(...)` / `r._ctrl_click(x, y)` hold Ctrl over LECE `/input` to move items between inventory, stash,
  trade or reward slots: needs a LECE build after 1.6.11, on 1.6.11 it arrives as a plain click),
  typed chat (`r.chat("/goto 1_1_town")`, GM commands a tester would type). `r.request(...)` / `r.rpc(...)` are for
  waiting and setup (`area:wait`, login), not for doing the thing under test.
- **Pass only on screen evidence.** A check returns truthy only when the screenshot shows the result: `r.ocr(box=...)`
  text, a `locate()` match of a reference crop, or a pixel diff of a small static region. Log lines can explain a
  failure but never make a step pass.
- **Off variant.** Mark steps that need your change with `expect_off=False`, and turn the change off in `prepare(r, v)`
  for `v == "off"` (before the stack starts; a chat toggle after login is often too late), or point `CHECKOUT["off"]` at
  a worktree of `origin/main` for a core fix. Those steps must fail off: that proves the test sees the change.
- **Leave the character as you found it** in `teardown(r, v)`, and change area once before the end so the server saves.

## Multi-client mode (optional)

When several agents run robots on one machine, give each its own copy of the game client and set
`[clients] lock = true` with `user` (your own client, never driven) and `agents` (name -> client folder) in
`devtools.toml`. Then:

```
powershell -File robot/client-lock.ps1 take -Owner <task> -Checkout <checkout>   # points <checkout>\Client at a free agent client
$env:ROBOT_LOCK_OWNER = "<task>"   # or auto_run.py ... --owner <task>
python robot/auto_run.py <scenario>
if ($LASTEXITCODE -eq 0) {
    powershell -File robot/client-lock.ps1 release -Owner <task>
} # On failure, keep the lock until you confirm shutdown and restoration.
powershell -File robot/client-lock.ps1 status
# Each lock directory contains an exclusive claim file and owner.txt.
powershell -File robot/idle-locks.ps1 -Minutes 30   # agent clients held that long with no game running on them
```

`take` again under the same owner reuses its client. In `lock_dir`: `client-max.txt` caps how many agent clients are
held at once, `client-reserve.txt` hands the next free client to the owner named in it, `robots-paused.flag` stops
all agent takes (waiting ones keep waiting) and makes `auto_run.py` refuse to start (exit 2), and `client-lock.log` records every take/release with PID and parent PID.
After confirmed shutdown and restoration, release the client promptly: a lock held by an agent that has stopped blocks every other agent.

The robot then refuses any client that is not an agent client whose lock `<owner>` holds (`lock_dir/client-<name>.lock\owner.txt`).
It checks before `start()`, every `request`/`chat`/`rpc`, key, typed text, click, and `stop()`. `[robot] max_agent_stacks`
caps how many robot stacks run at once (measure it with `stacks/loadtest.py`; 0 = no cap).

`stop()` does nothing unless this Robot's `start()` launched something; then it runs `live.ps1 -Agent -Stop` and kills
only its own client PID and the GameServer PIDs recorded right after its servers started (processes whose
`GameServer.X.dll`/`.exe` lies under exactly this checkout).

## Session startup

The robot refreshes the session gateway list from the selected client before launch, including copies on another
drive. Launch and the wait for the native menu share a 60-second deadline. Older checkouts without a readiness signal
and runs with `ROBOT_READY=fixed` use the original ten-second delay within that budget. Reports include `setup_s`
through successful scenario setup.
Shutdown waits up to 30 seconds for client and server processes to exit. If shutdown cannot be confirmed, the run
fails and skips restoring `stack.json` and calling `finish()`. Serial A/B stops before the next variant.
Keep the lock until you verify exit and restore files.

## Backends

`[robot] backend` (env `ROBOT_BACKEND`) picks how the robot sees and drives the client:

- `window`: PrintWindow screenshots and posted window messages (below). Works with any client.
- `lece`: the control plane of [LocalExile-ClientExtender](https://github.com/LocalExile/LocalExile-ClientExtender)
  (LECE) 1.5+ in the client. `start()` gives the client `LECE_CTL_PORT` = the stack's port base + `[robot]
  lece_port_offset` (default 50, inside the stack's block of 100) and a fresh random `LECE_CTL_TOKEN`, so LECE writes no
  token file and only this run can talk to it; the token is never logged. Screenshots (`/screenshot`; an open LECE overlay is
  always hidden first, `lece_overlay_in_shots = false` also leaves out the hidden overlay layer such as other mods' HUD
  and toasts, and it is forced off while the overlay mod below is loaded), keys, typed text, clicks and hover (`/input`) then go over
  `http://127.0.0.1:<port>` (never through a proxy). `start()` fails if that port is already in use or no LECE 1.5+
  answers within 60 s. The LECE screenshot is resized to the window's client area if it differs (logged once), so refs
  and click coordinates stay in one space.
- `auto` (default): `lece` when the client answers as LECE 1.5+, else `window`. The log says which one it uses and
  why. A client without LECE 1.5 costs up to 15 s per start before the fallback; set `backend = "window"` to skip it.

Tested end to end on a live agent client: `inventory_ocr` passes with `window` (LECE 1.4.1), `lece` and `auto` (LECE
1.5.0), and `auto` on 1.4.1 falls back to `window` after 15 s. With LECE the control plane answered on port base + 50,
a screenshot took about 0.3 s, keys, hover and typed chat text (with fakefocus attached) worked, and `/wait` matched `in_game` and the area after
`/goto`. LECE 1.5.0 closes the connection instead of answering `matched: false` when an `in_game`, `area` or
`mod_loaded` wait times out ([LocalExile-ClientExtender#26](https://github.com/LocalExile/LocalExile-ClientExtender/issues/26),
fix in [#27](https://github.com/LocalExile/LocalExile-ClientExtender/pull/27)); `wait_state` reads that as not matched.
LECE 1.6.0 (3.29.3d, DX12, with a core checkout that has the `client-control.js` change below): `inventory_ocr` passes
with `auto` (LECE picked), keys and typed chat text (with fakefocus) work, and a timed-out `area` wait is answered with
`matched: false` (the 1.5.0 workaround is not used).

LECE 1.6.0 hooks the entries of the client's socket writer and instance send. A core checkout whose
`scripts/dev/client-control.js` still checks those entry bytes refuses the client (`game:open failed: ... Unsupported
client: write code differs`). It needs a `client-control.js` that checks them 16 bytes past the entry on 3.29.3d;
`node robot/test_client_control.cjs <checkout>` tells you whether yours does (offline, exit 0 = yes). On 3.29.3c the
core repo still checks the entry, so LECE 1.6.0 on 3.29.3c is refused.

With LECE, `r.wait_state("in_game")` / `("area", "<area id>")` / `("mod_loaded", "<mod id>")` waits on the client's own
state (`/wait`). Like `r.request`, it is for waiting, never what makes a step pass. The OCR, `locate` and pixel checks
work the same on either backend. `fakefocus` stays attached with LECE too: tested on LECE 1.5.0, its `/input` keys
work without it, but typed chat text (`char`) does not appear unless the client believes it has focus. Attach commands from other shells (`robot.py shot|key|...`) do not know the run's token and always
use the window backend.

## Optional overlay mod

The [overlay mod](https://github.com/LocalExile/LocalExile-Mods/tree/main/mods/overlay) (LocalExile-Mods, needs LECE
1.5+ and the LECE backend) adds control actions. The robot never needs it; when present it is used read-mostly:

- **Detection.** After LECE connects and again after login, `GET /results` tells: `available: false`
  (`mod_action_not_registered`) means no mod. `r.overlay_mod` holds the result; the log says when it is loaded.
- **`r.setup_cmd("/goto 1_1_town")`** runs a chat or GM command for **setup or teardown only**. With the mod it goes
  through `/action/cmd` (after waiting up to 5 s for the mod's server half) and waits for a new reply in its
  `/results` (replies already there for the same command never count). It raises when the reply has `ok: false` (for
  example blocked by the mod's `allowGmActions` / `allowedAccounts`), when the mod could only send the line as plain
  chat (`via: chat_fallback`: the command **may have run**, there is just no reply to check, so do not retry it
  blindly) or when no reply comes. `ok: true` only means the command ran: the returned `lines` can still hold a
  refusal (wrong area name and so on), so check that the setup took effect, on screen or with `r.rpc`. After a timeout
  the server command may still be running, and while it runs the mod captures chat replies, so `r.chat` replies may
  not show; the robot then refuses further `setup_cmd` through the mod for that run. Without the mod it uses `r.chat`.
  Never use it for the step under test, and never as proof: the reply is captured on the server, not shown on screen.
- **`r.chat` stays on client_control, never LECE `POST /cmd`.** With the mod loaded, `/cmd` runs over its bridge, the
  reply never reaches chat, and a step proven by OCR of chat would break.
- **Screenshots.** Under LECE every `r.shot()` first hides an open overlay (`/overlay {"visible": false}`, then waits
  for `overlay_hidden`). While the mod is loaded shots leave the overlay layer out (`includeOverlay: false`), because
  the mod draws a checklist HUD strip in the top right corner (over the minimap) and toasts in the bottom right even
  while the overlay is hidden. To turn the strip off for good, set `"showHudStripWhenHidden": false` in the mod's
  `overlay-settings.json` in its client mod folder (or its Settings page). The robot does not write it, since the
  client folder may be shared with your own play.
- **Keys.** `r.key` refuses Insert (overlay toggle) and Home (the mod's snapshot). F7-F10 still reach the game but also
  step or mark the mod's checklist and append to its `markers.jsonl` (rebind with `hkPrevStep`, `hkNextStep`,
  `hkMarkPass`, `hkMarkFail` in `overlay-settings.json`); the log notes it when the robot sends one.
- **Failures.** When a step or the setup fails, `auto_run.py` writes `overlay-diagnostics.json` into the run folder:
  the mod's last 40 command replies, drift and packets. Telemetry for diagnosis, never a verdict. Packet counts are
  usually stale: the mod refreshes them only on connect or while its Packets page is open, which the robot never
  leaves open. The replies are server command output and can name characters or accounts: check the file before
  attaching a run folder to a public issue or PR, as with screenshots.
- **Monitor.** While a run has the mod, the robot writes `data\clients\robot\overlay-telemetry.json` every 2 s (drift,
  packets/s; no token) and `stacks/monitor.py` shows drift, server tick and packets/s on that stack's tile. `stop()`
  ends the writer and removes the file. Packets/s usually shows the value from connect time, or nothing (see above).
- **Shared servers.** The mod's permissions default to everyone. That is fine for a solo loopback robot stack; set its
  `allowedAccounts` before using it on a server other people join.

Tested on a live client (LECE 1.5.0, overlay mod from LocalExile-Mods main, one robot stack): the robot detects the
mod after login, `r.chat` runs over its bridge (the scenario's `/goto` worked), an overlay opened through `/overlay` is
hidden before the evidence shot, and `/drift` answers. At the robot's 30 fps cap, fps was the same with the overlay shown
and hidden (30.0 / 30.2 / 30.1); the cost above the cap was not measured. Not tested live yet (only against the fake
control plane in `test_lece.py`): `setup_cmd()` reply matching (command text plus time; the mod gives no request id),
whether PrintWindow shots (window backend) include the overlay layer, and the mod's cost with several robot stacks.
Compare runs with the mod on and off on the monitor before enabling it on robot clients by default.

## How it works

- Screenshots: `PrintWindow(hwnd, 3)` works on the background DirectX window (~200 ms).
- Keys and clicks: posted `WM_KEYDOWN/UP` and `WM_MOUSEMOVE` + `WM_LBUTTONDOWN/UP` (client coordinates) work in the
  background, on game and mod UI alike. Posted keys carry no modifiers, so bind what you test to plain keys.
- Typing: text boxes accept posted `WM_CHAR` only while the client thinks it has the focus. `fakefocus.py` hooks
  `GetForegroundWindow` / `GetActiveWindow` / `GetFocus` inside the game process (Frida) to return its own window, then a
  posted `WM_ACTIVATEAPP` 0/1 runs the client's focus-gained path. `Robot.start()` does this automatically.
  Frida unpacks its ~60 MB agent into `%TEMP%\frida-<hash>` on every attach and leaves it behind when the robot is
  killed; `attach()` first deletes `frida-*` folders in the temp folder older than 30 minutes. Each is renamed
  first, which Windows refuses while a file in it is open, so a folder still in use is skipped whole. Without that, many runs fill the system drive.
- OCR: `ocr.ps1` uses the Windows OCR engine (Windows PowerShell 5.1, the en-US OCR language).
  Text is upscaled 3x first; pass a box around the text you expect for speed and reliability.
- Finding things: `locate(ref)` = exact full-resolution normalised cross-correlation against PNGs in `refs\` (crop
  them from your own screenshots with `robot.py crop`). Clicks are offsets from an anchor ref, never guessed
  coordinates. `guard()` stops the run if a `refs\danger_*.png` (e.g. a crop of the destroy-item dialog you made) shows
  up. No refs ship with this repo.

## Gotchas

- `Robot()` changes the working directory to the checkout: use absolute paths (`robot.HERE`, `robot.RUNS`).
- `locate` returns numpy ints: cast with `int()` before `PostMessageW`.
- Servers die with the shell call that started them: keep stack + client in one process (`auto_run.py`, `robot.py up`).
- `live.ps1` cannot hard-link `gateway_list.txt` across drives: the robot copies it into `data\clients\robot`.
- Saves flush only on area change / logout: `/goto` somewhere before stopping if the run must keep its changes.
- Esc with nothing open opens the game menu.
- Animated UI (previews, effects) always diffs as "changed": compare small static regions.
- Step names become file names: no `:` or other characters Windows forbids.
