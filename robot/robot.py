"""Robot tester for the drawn LocalExile client: a session client in the background (never focused),
PrintWindow screenshots, posted keyboard/mouse messages, client_control (Frida) requests and log waits.
With LocalExile-ClientExtender 1.5+ in the client ([robot] backend = auto|lece), screenshots, input and waits go
through its 127.0.0.1 control plane instead (class Lece); attach commands from other shells always use the window.
Library (used by auto_run.py) and a small CLI:
  robot.py up [--hold S]       start servers + the 'robot' session client, log in [game] character, hold S s (background)
  robot.py shot <out.png> | key <name> | type <text> | chat </cmd> | click-ref <ref> | locate <ref>   (attach)
  robot.py raw <hex C->S packet> | req <client_control request JSON>                                   (attach)
  robot.py ocr <shot.png> [x y w h] | self-test                                                        (offline)
  robot.py locate <ref> <shot.png> | crop <shot.png> x y w h <name>                                    (offline)
Settings: devtools.toml (see devtools.example.toml). In multi-client mode ([clients] lock = true) everything but the
offline commands needs ROBOT_LOCK_OWNER = the -Owner holding the client-lock.ps1 lock of <checkout>\\Client.
"""
import copy, ctypes, ctypes.wintypes as W, http.client, json, os, queue, re, secrets, shutil, subprocess, sys, tempfile, threading, time
from pathlib import Path
import numpy as np
from PIL import Image

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import devtools_config

CFG = devtools_config.load()
REFS = HERE / "refs"
RUNS = CFG["robot"]["runs_dir"]
DEFAULT_CHECKOUT = Path(os.environ["ROBOT_CHECKOUT"]) if os.environ.get("ROBOT_CHECKOUT") else CFG["robot"]["checkout"]
# Multi-client mode: robots run only on <checkout>\Client = one of the agent clients, never the user's own copy.
LOCKING = bool(CFG["clients"]["lock"])
AGENT_CLIENTS = CFG["clients"]["agents"]
LOCK_DIR = CFG["clients"]["lock_dir"]
SESSION = "robot"
BACKENDS = ("auto", "lece", "window")
BACKEND = (os.environ.get("ROBOT_BACKEND") or CFG["robot"]["backend"]).strip().lower()  # start() refuses others
CTL_ENV = ("LECE_CTL_PORT", "LECE_CTL_TOKEN", "NATIVEMODS_CTL_PORT", "NATIVEMODS_CTL_TOKEN")
WAIT_CONDITIONS = ("in_game", "area", "mod_loaded", "handshake", "overlay_ready", "overlay_visible", "overlay_hidden")
u, g = ctypes.windll.user32, ctypes.windll.gdi32
u.SetProcessDPIAware()

VK = {**{c: ord(c) for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"},
      "Esc": 0x1B, "Enter": 0x0D, "Tab": 0x09, "Space": 0x20, "Backspace": 0x08,
      **{f"F{i}": 0x6F + i for i in range(1, 13)}, "Left": 0x25, "Up": 0x26, "Right": 0x27, "Down": 0x28,
      "Ctrl": 0x11, "Shift": 0x10}


class RobotError(Exception):
    pass


class Crash(RobotError):
    pass


def game_processes():
    # psutil, not tasklist: tasklist took 2-4 s per call on a loaded machine (check_alive up to 12 s), and check_alive runs before every request
    import psutil
    return [(p.info["name"], p.pid) for p in psutil.process_iter(["name"]) if (p.info["name"] or "").startswith("Game")]


MAIN_CHECKOUT = CFG["core"]["checkout"]  # the user's own stack: never counted against the cap
# 0 = no cap; size it to your RAM (stacks/loadtest.py, which sets ROBOT_MAX_AGENT_STACKS=0 for its own instances)
MAX_AGENT_STACKS = int(os.environ.get("ROBOT_MAX_AGENT_STACKS", CFG["robot"]["max_agent_stacks"]))


SERVER_RE = re.compile(r"(.+?)[\\/]src[\\/]GameServer\.(\w+)[\\/].*GameServer\.\2\.(dll|exe)$", re.I)


def server_processes():
    """(pid, checkout, server name) of every GameServer.X running from a checkout, whether started as
    `dotnet <checkout>\\src\\GameServer.X\\...\\GameServer.X.dll` (live.ps1) or as GameServer.X.exe (dotnet watch)."""
    import psutil
    found = []
    for p in psutil.process_iter(["exe", "cmdline"]):
        try:
            for arg in [p.info["exe"] or ""] + (p.info["cmdline"] or []):
                m = SERVER_RE.match(arg)
                if m:
                    found.append((p.pid, Path(m.group(1)).resolve(), m.group(2)))
                    break
        except (psutil.Error, OSError):
            pass
    return found


def running_stacks():
    """Checkouts (resolved, lower-case strings) with a running Gateway."""
    return {str(c).lower() for _, c, name in server_processes() if name.lower() == "gateway"}


def check_stack_cap(checkout):
    """Refuse to start one stack more than [robot] max_agent_stacks; core.checkout (the user's stack) never counts."""
    if not MAX_AGENT_STACKS:
        return
    mine = str(Path(checkout).resolve()).lower()
    agents = running_stacks() - ({str(MAIN_CHECKOUT.resolve()).lower()} if MAIN_CHECKOUT else set())
    if mine not in agents and len(agents) >= MAX_AGENT_STACKS:
        raise RobotError(f"{len(agents)} agent stacks already run (cap {MAX_AGENT_STACKS}): {sorted(agents)}")


LOCK_OWNER_ENV = "ROBOT_LOCK_OWNER"


def require_lock(checkout, owner):
    """Multi-client mode ([clients] lock = true): every action on a checkout's stack or client needs the caller to hold
    the lock of the agent client that <checkout>\\Client resolves to: owner.txt must read "<owner> since ...". Without
    it, one robot's stop() can kill another agent's running client and stack. Returns the agent client's key.
    Single-client mode: nothing to check, returns None."""
    if not LOCKING:
        return None
    client = Path(os.path.realpath(Path(checkout) / "Client"))
    key = next((k for k, c in AGENT_CLIENTS.items() if Path(os.path.realpath(c)) == client), None)
    take = f"client-lock.ps1 take -Owner <task> -Checkout {checkout}, then set {LOCK_OWNER_ENV}=<task>"
    if key is None:
        raise RobotError(f"{checkout}\\Client ({client}) is not one of the agent clients {sorted(AGENT_CLIENTS)}: {take}")
    if not owner:
        raise RobotError(f"no lock owner: set {LOCK_OWNER_ENV} (auto_run.py --owner) to the -Owner that took client {key}")
    f = LOCK_DIR / f"client-{key}.lock" / "owner.txt"
    holder = f.read_text(encoding="utf-8-sig", errors="replace").strip() if f.exists() else ""
    if not holder.startswith(f"{owner} since "):
        raise RobotError(f"client {key} ({client}) is held by {holder or 'nobody'!r}, not {owner!r}: "
                         f"refusing to touch the stack or client of {checkout}")
    return key


LECE_ERRORS = (OSError, ValueError, http.client.HTTPException)  # no answer, bad JSON, broken HTTP


class Lece:
    """Control plane of LocalExile-ClientExtender 1.5+ inside the client: http://127.0.0.1:<port>, bearer token.
    The robot picks the token (LECE_CTL_TOKEN, >= 32 chars), so LECE writes no token file; it is never logged."""

    def __init__(self, port, token):
        self.base, self.token = f"http://127.0.0.1:{port}", token
        self.sdk = None  # sdkVersion from /health, set by Robot when it picks this backend

    def call(self, path, body=None, timeout=10):
        import urllib.error, urllib.request
        req = urllib.request.Request(self.base + path, method="POST" if body is not None else "GET",
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})
        # never through HTTP_PROXY / the system proxy: it would receive the bearer token
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=timeout) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:  # LECE answers errors as JSON too (401, 415, 503 ...)
            try:
                return {"ok": False, "status": e.code, **json.loads(e.read() or b"{}")}
            except ValueError:
                return {"ok": False, "status": e.code}

    def health(self):
        """/health, or None while nothing answers on the port."""
        try:
            return self.call("/health", timeout=2)
        except LECE_ERRORS:  # also a non-HTTP program on the port
            return None

    def input(self, kind, **kw):
        r = self.call("/input", {"kind": kind, **kw})
        if not r.get("ok"):
            raise RobotError(f"LECE /input {kind}: {r}")

    def screenshot(self, overlay=True):
        import base64, io
        r = self.call("/screenshot", {"includeOverlay": overlay, "timeoutMs": 3000}, timeout=10)
        if not r.get("ok") or not r.get("pngBase64"):
            raise RobotError(f"LECE /screenshot: { {k: v for k, v in r.items() if k != 'pngBase64'} }")
        return Image.open(io.BytesIO(base64.b64decode(r["pngBase64"]))).convert("RGB")

    def action(self, name, body=None, timeout=10):
        """POST /action/<name>: a control action a client mod registered. Without that mod LECE answers
        {"available": false, "reason": "mod_action_not_registered"}."""
        return self.call(f"/action/{name}", body if body is not None else {}, timeout=timeout)

    def wait(self, condition, value=None, timeout=10):
        """True when matched, False on timeout; anything else (unknown condition, 401, 503 ...) raises."""
        if condition not in WAIT_CONDITIONS:
            raise RobotError(f"LECE /wait: unknown condition {condition!r} (one of {', '.join(WAIT_CONDITIONS)})")
        ms = max(50, min(60000, int(timeout * 1000)))
        t0 = time.monotonic()
        # the server ignores a non-string value (e.g. an int area id): always send a string
        try:
            r = self.call("/wait", {"condition": condition, "timeoutMs": ms, **({"value": str(value)} if value is not None else {})},
                          timeout=ms / 1000 + 5)
        except (http.client.RemoteDisconnected, ConnectionResetError, ConnectionAbortedError):
            # LECE 1.5.0 (ClientExtender#26, fix PR #27): a timed-out in_game/area/mod_loaded wait closes the connection
            # instead of answering matched:false. Only that version: on others a drop is a real error.
            if self.sdk == "1.5.0" and condition in ("in_game", "area", "mod_loaded") \
                    and time.monotonic() - t0 >= ms / 1000 - 0.1:
                return False
            raise

        if "matched" not in r or r.get("status"):
            raise RobotError(f"LECE /wait {condition}: {r}")
        return bool(r["matched"])


def lece_version_ok(health):
    """True when /health reports sdkVersion 1.5 or later."""
    try:
        return tuple(int(x) for x in str((health or {}).get("sdkVersion", "")).split(".")[:2]) >= (1, 5)
    except ValueError:
        return False


def utc_seconds(stamp):
    """Epoch seconds of a .NET round-trip UTC stamp ("2026-01-02T03:04:05.1234567Z"); 0 when unreadable."""
    from datetime import datetime, timezone
    m = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d+))?(Z|[+-]00:00)?", str(stamp or ""))
    if not m:
        return 0
    t = datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
    return t + float("0." + m.group(2)) if m.group(2) else t


def port_listening(port):
    import socket
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", int(port))) == 0


def sync_gateway_list(checkout, folder):
    """Refresh cross-drive copies without writing through a stale hard link."""
    src = checkout / "Client" / "gateway_list.txt"
    dst = folder / src.name
    folder.mkdir(parents=True, exist_ok=True)
    if dst.exists() and (src.samefile(dst) or src.read_bytes() == dst.read_bytes()):
        return
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as f:
        tmp = Path(f.name)
    try:
        shutil.copy2(src, tmp)
        tmp.replace(dst)
    finally:
        tmp.unlink(missing_ok=True)


def render_settings(env, full_render):
    if full_render or env.get("ROBOT_FULL_RENDER") == "1":
        env.pop("LECE_RENDER_INTERVAL_MS", None)
        env.pop("LECE_IDLE_SLEEP_MS", None)
    elif env.get("ROBOT_MODE") == "1":
        env.setdefault("LECE_RENDER_INTERVAL_MS", "500")
        env.setdefault("LECE_IDLE_SLEEP_MS", "33")


def capped_config(src, fps, out):
    """Copy of the client settings file `src` with the frame cap set to `fps` (0 = no cap) in and out of focus."""
    on = "true" if fps else "false"
    values = {}
    for pair in os.environ.get("ROBOT_CONFIG", "").split(";"):
        if not pair:
            continue
        key, sep, value = pair.partition("=")
        if not sep or not key or pair.splitlines() != [pair]:
            raise RobotError("ROBOT_CONFIG expects semicolon-separated key=value pairs on one line")
        values[key] = value
    values.update(framerate_limit_enabled=on, background_framerate_limit_enabled=on)
    if fps:
        values.update(framerate_limit=str(fps), background_framerate_limit=str(fps))
    lines = Path(src).read_text(encoding="utf-8-sig").splitlines()
    for i, line in enumerate(lines):
        key = line.split("=", 1)[0].strip()
        if key in values:
            lines[i] = f"{key}={values.pop(key)}"
    if values:
        raise RobotError(f"{src} lacks {sorted(values)}")
    Path(out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return Path(out)


NO_FRAME = "No client frame within"


def patient_rpc(control, log, alive=None, limit=90.0):
    """client-control.js runs each command in the client's next main-loop frame and cancels it, unexecuted, when no
    frame comes within 5 s. Large area loads block the main loop longer than that, so area:wait / tp / character:play
    right after a /goto failed at random (about 1.4 % of runs). The command never ran, so it is re-sent until a frame
    comes or `limit` s pass; any other error is raised at once. `alive` (Robot.check_alive) runs before each re-send,
    so a client that died while loading fails as a crash, not after `limit`."""
    send = control.rpc

    def rpc(op, **kw):
        t0, n = time.monotonic(), 0
        while True:
            try:
                return send(op, **kw)
            except Exception as e:  # frida.core.RPCException
                if NO_FRAME not in str(e) or time.monotonic() - t0 > limit:
                    raise
                if alive:
                    alive()
                n += 1
                control.no_frame_retries += 1
                if n == 1:
                    log(f"client busy (no frame within 5 s) on rpc {op}: re-sending until a frame comes")
    control.rpc, control.no_frame_retries = rpc, 0
    return control


class Robot:
    def __init__(self, checkout=DEFAULT_CHECKOUT, run_dir=None, log=print, owner=None):
        self.checkout = Path(devtools_config.need(checkout, "[core] checkout (or [robot] checkout / env ROBOT_CHECKOUT)"))
        self._stack_json = None  # data\stack.json before start(): restored by stop() (live.ps1 -Agent rewrites it)
        self.run_dir = Path(run_dir) if run_dir else None
        self.log = log
        self.owner = owner or os.environ.get(LOCK_OWNER_ENV, "")
        self._pending_ready = None
        self.started = False  # set once start() launches anything: stop() does nothing before that
        self.server_pids = []  # GameServer* PIDs this run started (stop() kills these, never by name or path)
        self.pid = None
        self.launch_pending = False
        self.full_render = False
        self.render_ms = 0
        self.hwnd = None
        self.control = None
        self.lece = None  # Lece once the client answered as LECE 1.5+ (backend auto/lece), else None: window backend
        self.overlay_mod = False  # the optional overlay mod (LocalExile-Mods mods/overlay) answers on this client's LECE
        self.overlay_cmd_unsafe = None  # set when a setup_cmd timed out: the mod may still be capturing chat replies
        self._tel = None  # (stop event, thread) of the overlay telemetry writer
        self.marks = {}
        os.chdir(self.checkout)
        # Load this checkout's client_control by path, not a plain import. Its sibling imports still go through
        # sys.modules, so one process never drives two checkouts (auto_run.py --ab runs each variant in its own process).
        import importlib.util
        spec = importlib.util.spec_from_file_location(f"client_control_{abs(hash(str(self.checkout)))}",
                                                      self.checkout / "scripts" / "dev" / "client_control.py")
        if spec is None or not spec.origin or not Path(spec.origin).exists():
            raise RobotError(f"{self.checkout} has no scripts\\dev\\client_control.py: is [core] checkout a LocalExile checkout?")
        self.cc = importlib.util.module_from_spec(spec)
        sys.path.insert(0, str(self.checkout / "scripts" / "dev"))  # for client_control's own sibling imports
        spec.loader.exec_module(self.cc)

    # ---- logs -------------------------------------------------------------------------------------------
    @property
    def logs(self):
        folder = self.checkout / "data" / "clients" / SESSION
        # native/managed: logs of the optional LocalExile-ClientExtender (LECE) client mod, if installed; start() points
        # them into this session's folder (NATIVEMODS_*_LOG_PATH) so robots on other checkouts never mix in. Without
        # LECE they stay empty.
        return {"gateway": self.checkout / "logs" / "live-gateway.log",
                "managed": folder / "nativemods-managed.log",
                "native": folder / "nativemods-shim.log",
                "client": folder / "logs" / "Client.txt"}

    def own_servers(self):
        """PIDs of GameServer.X processes running from exactly this checkout (not from a sibling like <checkout>-fix)."""
        root = self.checkout.resolve()
        return [pid for pid, c, _ in server_processes() if c == root]

    def mark(self):
        """Remember every log's current size; wait_log/grep only look at what is written after the mark."""
        self.marks = {k: (p.stat().st_size if p.exists() else 0) for k, p in self.logs.items()}

    def new_text(self, name):
        p = self.logs[name]
        if not p.exists():
            return ""
        with open(p, "rb") as f:
            f.seek(self.marks.get(name, 0))
            data = f.read()
        return data.decode("utf-16-le" if data[:2] == b"\xff\xfe" else "utf-8", errors="replace")

    def grep(self, name, pattern):
        return re.findall(pattern, self.new_text(name), re.M)

    def wait_log(self, name, pattern, timeout=30):
        end = time.time() + timeout
        while time.time() < end:
            self.check_alive()
            hits = self.grep(name, pattern)
            if hits:
                return hits
            time.sleep(0.5)
        raise RobotError(f"no /{pattern}/ in {name} log within {timeout} s")

    # ---- stack / client ---------------------------------------------------------------------------------
    def ps(self, *args):
        return subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                               str(self.checkout / "scripts" / "dev" / "live.ps1"), *args],
                              capture_output=True, text=True, errors="replace")

    def own(self):
        """Refuse unless this caller holds the lock of the client <checkout>\\Client resolves to (require_lock)."""
        return require_lock(self.checkout, self.owner)

    def preflight(self):
        """Everything start() checks before it launches anything; auto_run calls it before a scenario's prepare()."""
        self.own()  # multi-client mode: also refuses the user's client (not an agent client)
        # -Agent: this checkout's own free port block (data\stack.json), so robots on other checkouts and a client
        # on the default ports run at the same time.
        check_stack_cap(self.checkout)
        # Another robot (or you) on this checkout would be restarted under its feet.
        if str(self.checkout.resolve()).lower() in running_stacks():
            raise RobotError(f"a stack already runs in {self.checkout} (another robot?); wait, or stop it if it is yours")

    def start(self, config=HERE / "robot_Config.ini", fps=None):
        """fps: frame cap (foreground and background), default env ROBOT_FPS else [robot] fps; 0 = uncapped."""
        if BACKEND not in BACKENDS:
            raise RobotError(f"backend {BACKEND!r} (ROBOT_BACKEND or [robot] backend): use one of {', '.join(BACKENDS)}")
        if self._pending_ready and self._pending_ready.is_alive():
            raise RobotError("previous client readiness worker still running")
        self.preflight()
        self.started = True
        sj = self.checkout / "data" / "stack.json"
        self._stack_json = sj.read_bytes() if sj.exists() else b""
        r = self.ps("-Agent", "-NoClient", "-Session", SESSION)
        self.server_pids = self.own_servers()  # no stack ran here before (preflight): these are this run's
        if "servers up" not in r.stdout:
            raise RobotError("servers did not start: " + (r.stdout + r.stderr)[-800:])
        # live.ps1 only warns when a module or mod fails to build, and the Gateway then loads that project's old dll:
        # the run would test stale code.
        if "did not build" in r.stdout + r.stderr:
            raise RobotError("a module or mod did not build, the run would use its old binaries: "
                             + next(l for l in (r.stdout + r.stderr).splitlines() if "did not build" in l))
        folder = self.checkout / "data" / "clients" / SESSION
        sync_gateway_list(self.checkout, folder)
        if fps is None:
            fps = int(os.environ.get("ROBOT_FPS", CFG["robot"]["fps"]))
        config = capped_config(config, fps, folder / "seed_Config.ini")
        env = dict(os.environ, Game_NULLIFIER_ARGS="--priority normal --no-eco-qos",
                   Game_CLIENT_SEED_CONFIG=str(config),
                   NATIVEMODS_LOG_PATH=str(self.logs["native"]), NATIVEMODS_MANAGED_LOG_PATH=str(self.logs["managed"]))
        env.pop("Game_CLIENT_NULLIFIER", None)
        render_settings(env, self.full_render)
        # Extreme Trace (opt-in): ROBOT_TRACE="input,frame,hooks" (or "all") passes LECE_TRACE and
        # LECE_TRACE_OUT into the launched client so NDJSON lands in the run directory.
        trace_channels = os.environ.get("ROBOT_TRACE", "").strip()
        if trace_channels:
            env["LECE_TRACE"] = trace_channels
            trace_dir = self.run_dir if self.run_dir else folder
            trace_dir.mkdir(parents=True, exist_ok=True)
            env.setdefault("LECE_TRACE_OUT", str(trace_dir / "lece-trace.ndjson"))
        for k in CTL_ENV:  # an inherited one would open a control plane (and a token file) the robot does not own
            env.pop(k, None)
        lece = None
        if BACKEND != "window":
            try:
                port = self.lece_port()
                if port_listening(port):  # e.g. a stale client of an earlier run: never probe a client we did not start
                    raise RobotError(f"LECE control port {port} is already in use")
                lece = Lece(port, secrets.token_hex(32))
            except RobotError as e:
                if BACKEND == "lece":
                    raise
                self.log(f"backend window: {e}")
        if lece:
            env.update(LECE_CTL_PORT=str(lece.base.rsplit(":", 1)[1]), LECE_CTL_TOKEN=lece.token)
        self.mark()
        self.launch_pending = True  # a failed launch can leave a client running without returning its PID
        launched = time.monotonic()
        try:
            r = subprocess.run([sys.executable, "scripts/dev/client_control.py", "game:open", "--session", SESSION],
                               capture_output=True, text=True, env=env, errors="replace", timeout=60)
        except subprocess.TimeoutExpired as e:
            raise RobotError("game:open timed out after 60 s without a confirmed PID") from e
        res = json.loads(r.stdout.strip().splitlines()[-1])
        if not res.get("ok"):
            hint = ("; with LECE 1.6.0 on 3.29.3d this can be an older client-control.js: check it with "
                    "node robot/test_client_control.cjs <checkout> (robot/README.md#backends)"
                    ) if "Unsupported client" in str(res) else ""
            raise RobotError("game:open failed: " + str(res)[:600] + hint)
        self.pid = res["result"]["pid"]
        if not self.pid:
            raise RobotError("game:open returned no PID")
        self.launch_pending = False
        if not os.environ.get("ROBOT_UNMUTE_AUDIO"):
            try:
                import mute_pid
                mute_pid.start_mute_guard(self.pid)
            except Exception as e:
                self.log(f"mute_pid guard skipped: {e}")
        self.wait_ready(launched)
        if os.environ.get("ROBOT_NOFRAME_RETRY") != "0":  # "0": the old fail-at-once behaviour (A/B)
            patient_rpc(self.control, self.log, self.check_alive)
        if lece:
            self.connect_lece(lece)
        intervals = self.grep("native", r"\[PERF\] LECE_RENDER_INTERVAL_MS=(\d+) .* on")
        self.render_ms = int(intervals[-1]) if intervals else 0
        if not os.environ.get("ROBOT_UNMUTE_AUDIO"):
            try:
                import mute_pid
                muted = mute_pid.mute_process(self.pid, True)
                self.log(f"muted client pid {self.pid} audio sessions ({muted})")
            except Exception as e:
                self.log(f"mute_pid skipped: {e}")
        self.focus()  # also with LECE: its "char" input is dropped unless the client thinks it has focus

    def wait_ready(self, launched=None):
        t0 = time.monotonic() if launched is None else launched
        deadline = t0 + 60  # game:open can itself wait for native readiness
        timeout = "client did not reach its login screen within 60 s of game:open"
        # Keep window lookup tied to this launch even if a blocked call returns after stop().
        launch = copy.copy(self)
        result = queue.SimpleQueue()
        decided = threading.Event()
        accepted = False

        def check_time():
            if decided.is_set() or time.monotonic() >= deadline:
                raise RobotError(timeout)

        def poll():
            manager = None
            entered = False
            try:
                check_time()
                if launched is not None:
                    launch.hwnd = None
                    manager = launch.cc.ClientControl(SESSION)
                    check_time()
                    launch.control = manager.__enter__()
                    entered = True
                    check_time()
                fixed = os.environ.get("ROBOT_READY") == "fixed" or not hasattr(launch.control, "ready")
                remaining = 20  # old 10 s wait for older checkouts and A/B
                while remaining:
                    check_time()
                    launch.sink()
                    check_time()
                    if fixed:
                        remaining -= 1
                    else:
                        try:
                            launch.control.ready(timeout=0)
                            break
                        except TimeoutError:
                            pass
                    time.sleep(min(0.5 if fixed else 0.25, max(0, deadline - time.monotonic())))
                result.put(None)
                decided.wait()  # only the caller can transfer ownership to stop()
            except Exception as e:
                result.put(e)
            finally:
                if manager is not None and not accepted:
                    if entered:
                        manager.__exit__(None, None, None)
                    else:
                        manager.close()

        worker = threading.Thread(target=poll, daemon=True)
        worker.start()
        try:
            error = result.get(timeout=max(0, deadline - time.monotonic()))
            check_time()
            if error:
                raise error
            self.control, self.hwnd = launch.control, launch.hwnd
            accepted = True
        except queue.Empty:
            raise RobotError(timeout) from None
        finally:
            if not accepted:
                self._pending_ready = worker
            decided.set()
        self.log(f"client pid {self.pid}, window {self.hwnd}, ready {time.monotonic() - t0:.1f} s after game:open")

    def lece_port(self):
        """This stack's port base (data\\stack.json, written by live.ps1 -Agent) + [robot] lece_port_offset."""
        sj = self.checkout / "data" / "stack.json"
        try:
            base = json.loads(sj.read_text(encoding="utf-8-sig")).get("portBase", 0) if sj.exists() else 0
            base = int(base)
        except (OSError, ValueError, AttributeError, TypeError) as e:
            raise RobotError(f"cannot read the port base in {sj}: {e}")
        if not base:
            raise RobotError(f"no port base in {sj}: cannot pick a LECE control port (set [robot] backend = window)")
        return base + int(CFG["robot"]["lece_port_offset"])

    def connect_lece(self, lece, timeout=None):
        """Use LECE when it answers as 1.5+; backend auto falls back to the window, lece refuses. Waits up to timeout s
        for any answer (default: 60 s for lece; 15 s for auto, the delay every start pays on a client without LECE 1.5)."""
        if timeout is None:
            timeout = 60 if BACKEND == "lece" else 15
        end, h = time.time() + timeout, None
        while time.time() < end:
            self.check_alive()
            h = lece.health()
            if h is not None:  # any answer settles it (an older LECE, a 401, ...)
                break
            time.sleep(1)
        why = {k: h.get(k) for k in ("sdkVersion", "status", "error")} if h else f"no answer within {timeout} s"
        if lece_version_ok(h):
            self.lece, lece.sdk = lece, str(h.get("sdkVersion"))
            self.log(f"backend lece: LECE {h.get('sdkVersion')} on {lece.base}")
            self.detect_overlay_mod()
        elif BACKEND == "lece":
            raise RobotError(f"[robot] backend = lece but no LECE 1.5+ control plane on {lece.base}: {why}")
        else:
            self.log(f"backend window: no LECE 1.5+ control plane on {lece.base}: {why}")

    def wait_state(self, condition, value=None, timeout=10):
        """LECE only: wait for in_game | area (value = area id) | mod_loaded (value = mod id) | handshake |
        overlay_ready | overlay_visible | overlay_hidden. For waiting, never as a step's proof: True when matched."""
        if not self.lece:
            raise RobotError("wait_state needs the LECE backend (LocalExile-ClientExtender 1.5+)")
        self.own()
        return self.lece.wait(condition, value, timeout)

    # ---- optional overlay mod (LocalExile-Mods mods/overlay, needs LECE 1.5+) ---------------------------
    # Setup, teardown and diagnostics only: nothing it returns is screen evidence, so it never decides a step.
    def detect_overlay_mod(self):
        """Feature detection: GET /results answers available:false (mod_action_not_registered) without the mod.
        Runs after connect_lece and again after login (client mods may load after the control plane is up)."""
        was = self.overlay_mod
        try:
            self.overlay_mod = bool(self.lece) and self.lece.call("/results", timeout=5).get("available") is True
        except LECE_ERRORS:
            self.overlay_mod = False
        if self.overlay_mod and not was:
            self.log("overlay mod loaded: LECE /cmd now runs over its bridge (no chat output), shots leave the overlay "
                     "out, setup_cmd() available, telemetry for the stack monitor")
            self._start_telemetry()

    def setup_cmd(self, line, timeout=10):
        """Run a chat/GM command for SETUP or TEARDOWN only (e.g. "/goto <area>", level, gold), never for the step
        under test and never as proof: the server's captured reply is not what the player sees.
        With the overlay mod: /action/cmd, then poll its /results for this command's new reply. Without it: the
        client_control chat path (r.chat). Raises when the reply has ok:false, when the mod could only send it as chat
        (it may have run anyway) or when no reply comes. ok:true only means the command ran: the returned "lines" may
        still hold a refusal, so check that the setup took effect (on screen or r.rpc) like any setup."""
        line = "/" + line.strip().lstrip("/")
        if not self.overlay_mod:
            self.log(f"setup_cmd {line} via chat (no overlay mod)")
            return {"via": "chat", "result": self.chat(line)}
        if self.overlay_cmd_unsafe:
            raise RobotError(f"setup_cmd {line}: refused, {self.overlay_cmd_unsafe}")
        self.own()
        self.check_alive()
        self._wait_overlay_bridge()

        def mine(e):
            return e.get("command", "").lstrip("/") == line[1:]
        seen = {(e.get("utc"), json.dumps(e.get("lines"))) for e in self.lece.call("/results", timeout=5).get("results", [])
                if mine(e)}  # replies to an earlier identical command (maybe a late one) never count
        sent = time.time() - 1  # results carry the client's UTC time; 1 s slack
        r = self.lece.action("cmd", {"command": line})
        if not r.get("ok"):
            raise RobotError(f"setup_cmd {line}: {r}")
        if r.get("via") != "overlay_bridge":
            raise RobotError(f"setup_cmd {line}: the mod sent it via {r.get('via')!r} (its server half is not connected): "
                             "it may have run, but there is no captured reply to check; do not retry blindly")
        self.log(f"setup_cmd {line} via overlay_bridge (setup only, not proof)")
        end = time.time() + timeout
        while time.time() < end:
            for e in self.lece.call("/results", timeout=5).get("results", []):
                if mine(e) and utc_seconds(e.get("utc")) >= sent and (e.get("utc"), json.dumps(e.get("lines"))) not in seen:
                    if not e.get("ok"):  # e.g. "Blocked by overlay settings.json (allowGmActions / allowedAccounts)."
                        raise RobotError(f"setup_cmd {line} failed: {e.get('lines')}")
                    return {"via": "overlay_bridge", "lines": e.get("lines", [])}
            time.sleep(0.3)
        # The mod captures chat replies while a server command runs: until it ends, r.chat replies may not show.
        self.overlay_cmd_unsafe = f"an earlier setup_cmd {line} got no reply within {timeout} s (it may still be running " \
                                  "and holding chat replies)"
        self.log(f"setup_cmd: {self.overlay_cmd_unsafe}; further setup_cmd through the mod refused in this run")
        raise RobotError(f"setup_cmd {line}: no reply in the overlay results within {timeout} s")

    def _wait_overlay_bridge(self, timeout=5):
        """/drift answers available:true once the mod's server half has handshaked; before that /action/cmd only
        falls back to plain chat."""
        end = time.time() + timeout
        while time.time() < end:
            try:
                if self.lece.call("/drift", timeout=3).get("available") is True:
                    return
            except LECE_ERRORS:
                pass
            time.sleep(0.3)
        self.log(f"overlay mod: server half not connected after {timeout} s")

    def overlay_diagnostics(self, name="overlay-diagnostics.json"):
        """On a failure: the overlay mod's results (last 40 command replies), drift and packets into the run folder,
        labelled as telemetry. Never raises; does nothing without the mod or a run folder."""
        if not (self.overlay_mod and self.lece and self.run_dir):
            return None
        out = {"note": "overlay mod telemetry for diagnosis, not screen evidence; packets may be stale"}
        for k in ("results", "drift", "packets"):
            try:
                out[k] = self.lece.call(f"/{k}", timeout=5)
            except LECE_ERRORS as e:
                out[k] = {"error": repr(e)}
        p = self.run_dir / name
        try:
            p.write_text(json.dumps(out, indent=1), encoding="utf-8")
        except Exception as e:  # best effort: never hide the failure being diagnosed
            self.log(f"overlay diagnostics not written: {e!r}")
            return None
        return p

    @property
    def telemetry_file(self):
        """Overlay mod telemetry for stacks/monitor.py (no token in it): the monitor cannot call LECE itself."""
        return self.checkout / "data" / "clients" / SESSION / "overlay-telemetry.json"

    def _start_telemetry(self):
        lece, stop = self.lece, threading.Event()
        tmp = self.telemetry_file.with_suffix(f".tmp.{os.getpid()}.{id(stop)}")

        def loop():
            while not stop.is_set():
                try:
                    packets = lece.call("/packets", timeout=3)
                    packets.pop("outgoing", None)  # per-opcode table: the monitor shows only the rates
                    snap = {"at": time.time(), "drift": lece.call("/drift", timeout=3), "packets": packets}
                    tmp.write_text(json.dumps(snap), encoding="utf-8")
                    os.replace(tmp, self.telemetry_file)
                except LECE_ERRORS:
                    pass
                stop.wait(2)
        t = threading.Thread(target=loop, daemon=True)
        self._tel = (stop, t)
        t.start()

    def _stop_telemetry(self):
        if self._tel:
            stop, t = self._tel
            stop.set()
            t.join(timeout=8)
            self._tel = None
        self.telemetry_file.unlink(missing_ok=True)

    def ensure_overlay_hidden(self):
        """Before a screenshot (LECE backend): an open LECE overlay covers the game UI under test, so hide it."""
        h = self.lece.health()
        if h and h.get("overlayVisible"):
            self.log("LECE overlay was open: hiding it before the screenshot")
            self.lece.call("/overlay", {"visible": False})
            if not self.lece.wait("overlay_hidden", timeout=3):
                raise RobotError("LECE overlay stays visible: no evidence shot")

    def focus(self):
        """Text boxes take posted WM_CHAR only while the client thinks it has the focus; the window itself is never
        activated (fakefocus.py answers GetForegroundWindow & co inside the game process only)."""
        if getattr(self, "_focus", None):
            return
        import fakefocus
        try:
            import frida  # noqa: F401  missing frida is a setup error, not "another robot holds the hooks"
        except ImportError:
            raise RobotError("typing needs frida: pip install -r requirements.txt")
        try:
            self._focus = fakefocus.attach(self.pid, self.window())
        except Exception as e:  # e.g. another robot process already holds the hooks: they keep working
            self.log(f"fake focus not attached here: {e}")
            self._focus = True
        u.PostMessageW(self.window(), 0x1C, 0, 0)  # WM_ACTIVATEAPP FALSE then TRUE: runs the client's "Gained focus"
        time.sleep(0.3)
        u.PostMessageW(self.window(), 0x1C, 1, 0)
        time.sleep(0.3)

    def stop(self):
        """Stop only what this Robot started. Nothing at all if start() refused or never ran: a refused start must
        never stop someone else's running stack on the same checkout."""
        if not self.started:
            return
        try:
            self.close_exception()  # capture it before the client is killed
        except Exception as e:
            self.log(f"stop: exception window check failed: {e!r}")
        try:
            if self.control:
                self.control.__exit__(None, None, None)
        except Exception:
            pass
        self.control = None
        self._stop_telemetry()
        self.lece = None
        self.overlay_mod = False
        self.overlay_cmd_unsafe = None
        try:
            self.own()
            stopped = self.ps("-Agent", "-Stop", "-Session", SESSION).returncode == 0
            time.sleep(3)
        except (RobotError, OSError) as e:
            stopped = False
            self.log(f"stop: {e}; killing only the PIDs this run started")
        pids = ([self.pid] if self.pid else []) + self.server_pids
        for pid in pids:
            subprocess.run(["taskkill", "/f", "/t", "/pid", str(pid)], capture_output=True)
        # taskkill may return while the client or Gateway still holds files needed by finish().
        import psutil
        deadline = time.monotonic() + 30
        for pid in pids:
            try:
                psutil.Process(pid).wait(timeout=max(0, deadline - time.monotonic()))
            except psutil.NoSuchProcess:
                pass
            except psutil.Error as e:
                raise RobotError(f"could not confirm exit of PID {pid}: {e}") from e
        if self.launch_pending:
            raise RobotError("client launch returned no confirmed PID")
        if not stopped or self.own_servers():
            raise RobotError("could not confirm stack shutdown")
        if self._pending_ready:
            self._pending_ready.join(timeout=0.1)
            if self._pending_ready.is_alive():
                raise RobotError("client readiness worker still running")
        self.restore_stack_json()
        self.started = False

    def restore_stack_json(self):
        """Put data\\stack.json back as it was before start(): left behind, -Agent's port block would also be used
        by your next plain live.ps1 run in this checkout."""
        if self._stack_json is None:
            return
        sj = self.checkout / "data" / "stack.json"
        if self._stack_json:
            sj.write_bytes(self._stack_json)
        else:
            sj.unlink(missing_ok=True)
        self._stack_json = None

    def login(self, character=None):
        """Log in with [game] account/password and enter `character` (default [game] character)."""
        g = CFG["game"]
        account = devtools_config.need(g["account"], "[game] account")
        pw = devtools_config.need(devtools_config.password(CFG), f"[game] password (or env {g['password_env']})")
        name = devtools_config.need(character or g["character"], "[game] character")
        self.request({"command": "login", "account": account, "password": pw})
        res = self.request({"command": "character:play", "name": name})
        if self.lece and not self.overlay_mod:
            self.detect_overlay_mod()
        return res

    def check_alive(self):
        if self.pid and (text := self.close_exception()) is not None:
            raise Crash(f"client pid {self.pid} showed an exception window: {text}")
        if self.pid and not any(pid == self.pid for _, pid in game_processes()):
            raise Crash(f"client pid {self.pid} is gone")

    def exception_window(self):
        """The client's visible message box (dialog class #32770, e.g. "Exception: Buffer Underflow"), or None."""
        found = []

        @ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
        def cb(h, _):
            pid, cls = W.DWORD(), ctypes.create_unicode_buffer(64)
            u.GetWindowThreadProcessId(h, ctypes.byref(pid))
            u.GetClassNameW(h, cls, 64)
            if pid.value == self.pid and cls.value == "#32770" and u.IsWindowVisible(h):
                found.append(h)
            return True
        u.EnumWindows(cb, 0)
        return found[0] if found else None

    def close_exception(self, timeout=10):
        """Capture a client exception window (exception-window.png in the run dir, its text in the log), then close it:
        WM_CLOSE, and kill the client if the window is still there after timeout s, so a hung dialog never stays on
        the user's screen. Returns the window's text, or None when there is none."""
        h = self.exception_window()
        if not h:
            return None
        texts = []

        @ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
        def child(c, _):
            b = ctypes.create_unicode_buffer(512)
            if u.GetWindowTextW(c, b, 512) and b.value.strip():
                texts.append(b.value.strip())
            return True
        title = ctypes.create_unicode_buffer(256)
        u.GetWindowTextW(h, title, 256)
        u.EnumChildWindows(h, child, 0)
        text = " | ".join([title.value] + texts)
        try:
            img = self.shot(hwnd=h, flags=2)  # PW_RENDERFULLCONTENT, whole window with its title bar
            self.save(img, "exception-window")
        except Exception as e:
            self.log(f"exception window capture failed: {e!r}")
        self.log(f"client exception window: {text}; closing it")
        u.PostMessageW(h, 0x10, 0, 0)  # WM_CLOSE
        end = time.time() + timeout
        while time.time() < end and u.IsWindow(h) and u.IsWindowVisible(h):
            time.sleep(0.5)
        if u.IsWindow(h) and u.IsWindowVisible(h):
            self.log(f"exception window still open after {timeout} s: killing client pid {self.pid}")
            subprocess.run(["taskkill", "/f", "/t", "/pid", str(self.pid)], capture_output=True)
        return text

    def request(self, req, timeout_ok=False):
        """One client_control request, e.g. {"command": "command", "text": "/state"}; raises unless ok."""
        self.own()
        self.check_alive()
        r = self.cc.run_request(self.control, req)
        if not r.get("ok"):
            raise RobotError(f"{req} -> {str(r)[:400]}")
        return r.get("result")

    def chat(self, text, wait=None):
        """Send a chat line; a slash command then waits `wait` s (client_control default 1.5) for its reply
        lines. Repeated commands whose replies don't matter (e.g. /kill every second) pass wait=0: the reply
        wait otherwise sets the cadence."""
        # Always client_control, never LECE POST /cmd: with the overlay mod loaded /cmd runs the line over its bridge,
        # so the reply never reaches chat and a step proven by OCR of chat would break (setup_cmd is for setup).
        return self.request({"command": "command", "text": text, **({} if wait is None else {"wait": wait})})

    def rpc(self, op, **kw):
        """Raw client_control rpc (e.g. "chat" with C->S bytes); scenarios use this, never r.control directly."""
        self.own()
        self.check_alive()
        return self.control.rpc(op, **kw)

    # ---- window -----------------------------------------------------------------------------------------
    def window(self):
        if self.hwnd and u.IsWindow(self.hwnd):
            return self.hwnd
        found = []

        @ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
        def cb(h, _):
            pid = W.DWORD()
            u.GetWindowThreadProcessId(h, ctypes.byref(pid))
            if pid.value == self.pid and u.IsWindowVisible(h):
                found.append(h)
            return True
        u.EnumWindows(cb, 0)
        if not found:
            raise RobotError("client window not found")
        self.hwnd = found[0]
        return self.hwnd

    def client_size(self):
        """(width, height) of the client area, or None while there is no window."""
        try:
            r = W.RECT()
            u.GetClientRect(self.window(), ctypes.byref(r))
        except RobotError:
            return None
        return (r.right, r.bottom) if r.right > 0 and r.bottom > 0 else None

    def sink(self):
        """Keep the robot's window under the user's windows without activating it (minimized it would not draw)."""
        try:
            u.SetWindowPos(self.window(), 1, 0, 0, 0, 0, 0x13)  # HWND_BOTTOM, NOSIZE|NOMOVE|NOACTIVATE
        except RobotError:
            pass

    def capture_clip(self, name, *, preset="combat", fps=None, roi=None, scale=None, crf=None,
                     encoder=None, backend=None, render_ms=0, out_dir=None, max_seconds=60.0,
                     cursor=False, capture_audio=False, mux_audio=False):
        """Return a ClipRecorder context manager capturing this client's window to MP4 + sidecar JSON."""
        from video_capture import ClipRecorder
        return ClipRecorder(
            name,
            robot=self,
            preset=preset,
            fps=fps,
            roi=roi,
            scale=scale,
            crf=crf,
            encoder=encoder,
            backend=backend,
            render_ms=render_ms,
            out_dir=out_dir,
            max_seconds=max_seconds,
            cursor=cursor,
            capture_audio=capture_audio,
            mux_audio=mux_audio,
        )

    def shot(self, path=None, hwnd=None, flags=3):
        """Screenshot of the client as a PIL image: LECE /screenshot, else PrintWindow (PW_CLIENTONLY|PW_RENDERFULLCONTENT)
        of the background window. hwnd/flags: PrintWindow of another window (e.g. flags=2: a dialog with its frame)."""
        if self.lece and hwnd is None:
            self.ensure_overlay_hidden()
        if self.render_ms and hwnd is None:
            time.sleep(self.render_ms / 1000 + 0.05)
        if self.lece and hwnd is None:
            # with the overlay mod the overlay layer also draws its HUD strip (top right) and toasts while hidden
            img = self.lece.screenshot(bool(CFG["robot"]["lece_overlay_in_shots"]) and not self.overlay_mod)
            # /input x, y are client coordinates: keep shots (refs, locate, click_ref) in the same space
            size = self.client_size()
            if size and img.size != size:
                if not getattr(self, "_size_warned", False):
                    self.log(f"LECE screenshot {img.size} != client area {size}: resized to the client area")
                    self._size_warned = True
                img = img.resize(size)
            if path:
                img.save(path)
            return img
        h = hwnd or self.window()
        r = W.RECT()
        if flags & 1:
            u.GetClientRect(h, ctypes.byref(r))
        else:
            u.GetWindowRect(h, ctypes.byref(r))
            r = W.RECT(0, 0, r.right - r.left, r.bottom - r.top)
        w, hh = r.right, r.bottom
        dc = u.GetDC(h)
        mdc = g.CreateCompatibleDC(dc)
        bmp = g.CreateCompatibleBitmap(dc, w, hh)
        g.SelectObject(mdc, bmp)
        u.PrintWindow(h, mdc, flags)
        bi = (ctypes.c_uint32 * 10)(40, w, (-hh) & 0xFFFFFFFF, 1 | (32 << 16), 0, 0, 0, 0, 0, 0)
        buf = ctypes.create_string_buffer(w * hh * 4)
        g.GetDIBits(mdc, bmp, 0, hh, buf, bi, 0)
        g.DeleteObject(bmp); g.DeleteDC(mdc); u.ReleaseDC(h, dc)
        img = Image.frombuffer("RGBA", (w, hh), buf, "raw", "BGRA", 0, 1).convert("RGB")
        if path:
            img.save(path)
        return img

    # ---- input (posted messages: work while the window is in the background) ----------------------------
    def key(self, name, hold=0.08):
        self.own()
        if name in ("Insert", "Home"):  # LECE: overlay toggle / overlay mod snapshot, never game input
            raise RobotError(f"key {name} is reserved by LECE / the overlay mod: the robot never sends it")
        if self.overlay_mod and name in ("F7", "F8", "F9", "F10"):
            self.log(f"note: {name} also steps or marks the overlay mod's checklist (markers.jsonl)")
        if self.lece:
            self.lece.input("keydown", code=VK[name])
            time.sleep(hold)
            self.lece.input("keyup", code=VK[name])
            time.sleep(0.15)
            return
        h, vk = self.window(), VK[name]
        sc = u.MapVirtualKeyW(vk, 0)
        u.PostMessageW(h, 0x100, vk, 1 | (sc << 16))
        time.sleep(hold)
        u.PostMessageW(h, 0x101, vk, 1 | (sc << 16) | (3 << 30))
        time.sleep(0.15)

    def type(self, text):
        self.own()
        for ch in text:
            if self.lece:
                data = ch.encode("utf-16-le")  # LECE "char" takes UTF-16 code units
                for i in range(0, len(data), 2):
                    self.lece.input("char", code=int.from_bytes(data[i:i + 2], "little"))
                time.sleep(0.03)
                continue
            u.PostMessageW(self.window(), 0x102, ord(ch), 1)
            time.sleep(0.03)

    def hover(self, x, y):
        """Move the mouse to client (x, y) without clicking, e.g. to show an item tooltip."""
        self.own()
        if self.lece:
            self.lece.input("move", x=int(x), y=int(y))
        else:
            u.PostMessageW(self.window(), 0x200, 0, (int(y) << 16) | int(x))
        time.sleep(0.12)

    def _click(self, x, y, button="left"):
        self.own()
        if self.lece:
            code = {"left": 1, "right": 2}[button]
            self.lece.input("move", x=int(x), y=int(y))
            time.sleep(0.12)
            self.lece.input("mousedown", code=code, x=int(x), y=int(y))
            time.sleep(0.08)
            self.lece.input("mouseup", code=code, x=int(x), y=int(y))
            time.sleep(0.2)
            return
        h = self.window()
        lp = (int(y) << 16) | int(x)
        down, up, mk = {"left": (0x201, 0x202, 1), "right": (0x204, 0x205, 2)}[button]
        u.PostMessageW(h, 0x200, 0, lp)
        time.sleep(0.12)
        u.PostMessageW(h, down, mk, lp)
        time.sleep(0.08)
        u.PostMessageW(h, up, 0, lp)
        time.sleep(0.2)

    def _ctrl_click(self, x, y, button="left"):
        """Ctrl+click client (x, y), e.g. to move an item between inventory, stash, trade or reward slots.
        Needs LECE with held modifiers on /input (a LECE build after 1.6.11): posted WM_KEYDOWN Ctrl does not
        reach the game's modifier state, and on LECE 1.6.11 the click arrives as a plain click."""
        self.own()
        if not self.lece:
            raise RobotError("Ctrl+click needs the LECE backend (posted Ctrl does not reach the game)")
        self.lece.input("keydown", code=VK["Ctrl"])
        try:
            time.sleep(0.08)
            self._click(x, y, button)
        finally:
            self.lece.input("keyup", code=VK["Ctrl"])
            time.sleep(0.15)

    def track_entities(self, prefix, seconds, start=None):
        """Poll LECE GET /entities?prefix=&limit=4096 as fast as it answers for `seconds`, e.g. prefix
        "Metadata/Projectiles/" right after a cast. Returns {id: {"path", "kind", "cells": [(t, gridX, gridY), ...]}}
        for every matching entity seen (t from `start`, default now); "cells"[-1] is where a projectile was last seen,
        i.e. where it ended. Entities already there before the call are included. The prefix is case-sensitive.
        Needs a LECE build with the /entities filter (LocalExile-ClientExtender PR #57); an older LECE ignores
        `prefix` and returns other entities, which raises RobotError instead of returning a wrong answer."""
        import urllib.parse
        self.own()
        if not self.lece:
            raise RobotError("track_entities needs the LECE backend")
        t0 = start or time.time()
        path = "/entities?limit=4096&prefix=" + urllib.parse.quote(prefix, safe="")
        seen = {}
        while time.time() - t0 < seconds:
            r = self.lece.call(path, timeout=5)
            if "status" in r:
                raise RobotError(f"LECE {path} -> {r}")
            for e in r.get("entities", []):
                if not e["path"].startswith(prefix):
                    raise RobotError(f"LECE ignored prefix {prefix!r} (got {e['path']}): needs the /entities filter")
                seen.setdefault(e["id"], {"path": e["path"], "kind": e["kind"], "cells": []})["cells"].append(
                    (round(time.time() - t0, 2), e["gridX"], e["gridY"]))
        return seen

    def ctrl_click_ref(self, ref, offset=(0, 0), button="left", threshold=0.85, region=None):
        """click_ref with Ctrl held."""
        self.guard()
        x, y, score = self.locate(ref, region=region)
        if score < threshold:
            raise RobotError(f"ref {ref} not on screen (best {score:.2f} at {x},{y})")
        self._ctrl_click(x + offset[0], y + offset[1], button)
        return x, y, score

    def click_ref(self, ref, offset=(0, 0), button="left", threshold=0.85, region=None):
        """Click the centre of a reference crop found on screen. There is no click on raw coordinates:
        a guessed position can pick up an item and open a Destroy dialog."""
        self.guard()
        x, y, score = self.locate(ref, region=region)
        if score < threshold:
            raise RobotError(f"ref {ref} not on screen (best {score:.2f} at {x},{y})")
        self._click(x + offset[0], y + offset[1], button)
        return x, y, score

    def guard(self):
        """Refuse to go on while a danger dialog (refs/danger_*.png, e.g. Destroy item) is on screen."""
        img = self.shot()
        for p in sorted(REFS.glob("danger_*.png")):
            x, y, s = self.locate(p.stem, img)
            if s >= 0.9:
                raise RobotError(f"danger dialog {p.stem} on screen at {x},{y}: stopping (needs a human)")

    # ---- matching ---------------------------------------------------------------------------------------
    def locate(self, ref, img=None, region=None):
        """Best match of refs/<ref>.png: (centre x, centre y, score 0..1, normalised cross-correlation)."""
        img = img or self.shot()
        return locate(Image.open(REFS / f"{ref}.png"), img, region)

    def changed(self, a, b, box=None, level=24):
        """Share (0..1) of pixels that differ between two shots, optionally inside box (x, y, w, h)."""
        A, B = np.asarray(a, np.int16), np.asarray(b, np.int16)
        if box:
            x, y, w, h = box
            A, B = A[y:y + h, x:x + w], B[y:y + h, x:x + w]
        return float((np.abs(A - B).max(axis=2) > level).mean())

    def save(self, img, name):
        """Full shot as PNG plus a 640 px JPEG for viewing (image budget: look at the JPEG only if a check fails)."""
        if not self.run_dir:
            return None
        p = self.run_dir / f"{name}.png"
        img.save(p)
        small = img.copy()
        small.thumbnail((640, 640))
        small.save(self.run_dir / f"{name}.jpg", quality=70)
        return p

    def ocr(self, img=None, box=None, scale=3):
        """Text on screen (a fresh shot when img is None), optionally only inside box (x, y, w, h): list of lines."""
        return ocr(img if img is not None else self.shot(), box, scale)


def ocr(img, box=None, scale=3):
    """Windows OCR (ocr.ps1, Windows PowerShell 5.1 + the en-US OCR language) of a PIL image or image file:
    list of text lines. box = (x, y, w, h) crops first; scale enlarges the crop (small UI text reads better x2..x3)."""
    tmp = None
    if not isinstance(img, (str, Path)):
        fd, tmp = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        img.save(tmp)
        img = tmp
    try:
        args = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(HERE / "ocr.ps1"),
                "-Path", str(Path(img).resolve()), "-Scale", str(scale)]
        if box:
            args += ["-Box", ",".join(str(int(v)) for v in box)]
        r = subprocess.run(args, capture_output=True, text=True, errors="replace")
        if r.returncode:
            raise RobotError("ocr failed: " + (r.stderr or r.stdout)[-400:])
        return [l.strip() for l in r.stdout.splitlines() if l.strip()]
    finally:
        if tmp:
            os.unlink(tmp)


def has_text(lines, *words):
    """True when every word occurs (case-insensitive) in the OCR lines."""
    text = " ".join(lines).upper()
    return all(w.upper() in text for w in words)


def locate(tpl, img, region=None):
    T = np.asarray(tpl.convert("L"), np.float32)
    I = np.asarray(img.convert("L"), np.float32)
    ox = oy = 0
    if region:
        x, y, w, h = region
        I, ox, oy = I[y:y + h, x:x + w], x, y
    th, tw = T.shape
    if I.shape[0] < th or I.shape[1] < tw:
        return 0, 0, 0.0

    # normalised cross-correlation over every position, numerator by FFT, window sums by integral images
    t = T - T.mean()
    H, W = I.shape
    fh, fw = H + th, W + tw
    num = np.fft.irfft2(np.fft.rfft2(I, (fh, fw)) * np.conj(np.fft.rfft2(t, (fh, fw))), (fh, fw))
    num = num[:H - th + 1, :W - tw + 1]

    def window_sums(A):
        S = np.pad(A, ((1, 0), (1, 0))).astype(np.float64).cumsum(0).cumsum(1)
        return S[th:, tw:] - S[:-th, tw:] - S[th:, :-tw] + S[:-th, :-tw]

    n = th * tw
    s1, s2 = window_sums(I), window_sums(I.astype(np.float64) ** 2)
    var = np.maximum(s2 - s1 * s1 / n, 0)
    s = num / (np.sqrt(var * (t ** 2).sum()) + 1e-6)
    s[var < 1e-3 * n] = 0  # flat windows carry no match
    by, bx = np.unravel_index(np.argmax(s), s.shape)
    return ox + bx + tw // 2, oy + by + th // 2, float(s[by, bx])

def self_test():
    """Offline checks of the pure helpers; launches nothing."""
    rng = np.random.default_rng(1)
    img = Image.fromarray(rng.integers(0, 255, (120, 200, 3), np.uint8))
    x, y, s = locate(img.crop((50, 30, 80, 50)), img)
    assert (x, y) == (65, 40) and s > 0.99, (x, y, s)
    assert locate(img.crop((50, 30, 80, 50)), img, region=(0, 0, 40, 40))[2] < 0.9
    with tempfile.TemporaryDirectory() as d:
        out = capped_config(HERE / "robot_Config.ini", 30, Path(d) / "c.ini").read_text()
        assert "framerate_limit=30" in out and "background_framerate_limit_enabled=true" in out
        assert "framerate_limit_enabled=false" in capped_config(HERE / "robot_Config.ini", 0, Path(d) / "c.ini").read_text()
    assert has_text(["Inventory", "x"], "inventory") and not has_text(["a"], "b")
    m = SERVER_RE.match(r"D:\LE-fix\src\GameServer.Gateway\bin\Debug\net9.0\GameServer.Gateway.dll")
    assert m and m.group(1) == r"D:\LE-fix" and m.group(2) == "Gateway", m
    assert SERVER_RE.match(r"D:\LE\src\GameServer.Auth\bin\GameServer.Auth.exe").group(2) == "Auth"
    assert not SERVER_RE.match(r"D:\LE\src\GameServer.Auth\bin\GameServer.Gateway.dll")
    assert lece_version_ok({"sdkVersion": "1.5.0"}) and lece_version_ok({"sdkVersion": "2.0"})
    assert not lece_version_ok({"sdkVersion": "1.4.1"}) and not lece_version_ok(None) and not lece_version_ok({})
    assert utc_seconds("1970-01-01T00:00:01.5000000Z") == 1.5 and utc_seconds("1970-01-01T00:01:00Z") == 60
    assert utc_seconds("junk") == 0 and utc_seconds(None) == 0
    if not LOCKING:
        assert require_lock(".", "") is None
    import fakefocus
    with tempfile.TemporaryDirectory() as d:  # purge_stale: only old, unused frida-* folders go
        old = time.time() - 3600
        for n in ("frida-a", "frida-b", "frida-d", "other", "frida-c", "frida-e.stale"):
            p = Path(d) / n
            p.write_text("x") if n == "frida-c" else (p.mkdir(), (p / "f").write_text("x"))
            if n != "frida-b":
                os.utime(p, (old, old))
        held = open(Path(d) / "frida-d" / "f")  # in use: Windows refuses to rename its folder
        saved, tempfile.tempdir = tempfile.tempdir, d
        try:
            fakefocus.purge_stale()
            tempfile.tempdir = str(Path(d) / "missing")
            fakefocus.purge_stale()  # an unreadable temp folder is ignored
        finally:
            tempfile.tempdir = saved
            held.close()
        left = sorted(x.name for x in Path(d).iterdir())
        assert left == ["frida-b", "frida-c", "frida-d", "other"], left  # robot.py is Windows-only (ctypes.windll)
    print("robot self-test ok")


def main():
    a = sys.argv[1:]
    if not a:
        sys.exit(__doc__)
    if a[0] == "self-test":
        return self_test()
    if a[0] == "crop":
        img = Image.open(a[1])
        x, y, w, h = map(int, a[2:6])
        REFS.mkdir(exist_ok=True)
        img.crop((x, y, x + w, y + h)).save(REFS / f"{a[6]}.png")
        print("saved", REFS / f"{a[6]}.png")
        return
    if a[0] == "locate" and len(a) > 2:
        print(locate(Image.open(REFS / f"{a[1]}.png"), Image.open(a[2])))
        return
    if a[0] == "ocr":
        print("\n".join(ocr(a[1], tuple(map(int, a[2:6])) if len(a) >= 6 else None)))
        return
    r = Robot()
    if a[0] == "up":
        # Servers die with the shell that started them: run this as a background command, then use the
        # attach commands (shot, key, ...) from other calls while it holds.
        hold = int(a[a.index("--hold") + 1]) if "--hold" in a else 1800
        try:
            r.start()
            r.login()
            print("robot client up, pid", r.pid, flush=True)
            end = time.time() + hold
            while time.time() < end and any(pid == r.pid for _, pid in game_processes()):
                time.sleep(2)
        finally:
            r.stop()
        return
    # attach to the robot client running from this checkout (ROBOT_CHECKOUT), only with its client's lock
    try:
        r.own()
    except RobotError as e:
        sys.exit(str(e))
    import psutil
    exe = str(r.checkout / "Client" / "Game.patched.exe").lower()  # process paths show the junction (live.ps1)
    pids = [p.pid for p in psutil.process_iter(["exe"]) if (p.info["exe"] or "").lower() == exe]
    if len(pids) != 1:
        sys.exit(f"need exactly one Game.patched.exe running from {r.checkout}\\Client, found {pids}")
    r.pid = pids[0]
    if a[0] == "shot":
        r.shot(a[1])
        print("saved", a[1])
    elif a[0] == "key":
        r.key(a[1])
    elif a[0] == "type":
        r.type(a[1])
    elif a[0] == "locate":
        print(r.locate(a[1]))
    elif a[0] == "click-ref":
        print(r.click_ref(a[1]))
    elif a[0] == "chat":
        with r.cc.ClientControl(SESSION) as r.control:
            print(json.dumps(r.chat(a[1]))[:2000])
    elif a[0] == "raw":  # a C->S packet through the bridge, hex
        with r.cc.ClientControl(SESSION) as r.control:
            print(json.dumps(r.control.rpc("interaction", bytes=list(bytes.fromhex(a[1]))))[:2000])
    elif a[0] == "req":  # a client_control request as JSON
        with r.cc.ClientControl(SESSION) as r.control:
            print(json.dumps(r.request(json.loads(a[1])))[:4000])
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
