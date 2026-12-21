"""Read-only web monitor of every LocalExile stack on this machine ([core] checkout, its git worktrees and
[core] extra_checkouts from devtools.toml).

python monitor.py [--port N]   (default [monitor] port, 8765) then open http://127.0.0.1:N/   (--self-check: offline test, then exit)
Per checkout: its port block (data\\stack.json, else the default ports), which server ports listen, its GameServer*
processes and session clients (CPU, working set, commit, GPU memory, GPU %, 5 min history), each client's window
(PrintWindow every 2 s, /shot/<pid>.jpg) and FPS / 1 % low (one PresentMon session, if [monitor] presentmon is set),
plus machine totals and robot runs in progress. Robot clients with the optional overlay mod also show its drift, server
tick and packets/s (written by robot.py; packets may be stale). The page shows running stacks as fixed 3x3 tiles. Starts and stops
nothing. Listens on 127.0.0.1 only: the page shows screenshots of your game windows.
"""
import atexit, ctypes, ctypes.wintypes as W, io, json, re, subprocess, sys, threading, time
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psutil
from PIL import Image

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import devtools_config

CFG = devtools_config.load()
ROOT = CFG["core"]["checkout"]
RUNS = CFG["robot"]["runs_dir"]
# live.ps1 Get-Stack without a base (localexile.conf overrides are not read here)
DEFAULT_PORTS = {"patch": 12995, "patchWeb": 8080, "login": 20493, "control": 20495, "gateway": 6112}
OFFSETS = {"patch": 0, "patchWeb": 1, "login": 2, "control": 3, "gateway": 4}

state = {"at": None}
gpu = {"mem": {}, "util": {}, "at": None}
procs = {}  # pid -> psutil.Process, kept so cpu_percent has a previous sample
CLIENT_EXES = {"game.exe", "game.patched.exe"}  # explicit: a Game* prefix would also catch Windows' GameBar*.exe
PRESENTMON = CFG["monitor"]["presentmon"]  # None: no FPS columns
HISTORY = 150  # samples kept per process (2 s each = 5 min)
SHOT_WIDTH, SHOT_EVERY = 640, 2.0
history = {}  # pid -> deque of [cpu, wsMb, gpuPct, gpuMb, fps]
shots = {}  # pid -> (jpeg bytes, time)
clients = []  # client pids of the last sample, for shot_loop
u, g = ctypes.windll.user32, ctypes.windll.gdi32
u.SetProcessDPIAware()


_worktrees = {"at": 0, "list": []}


def worktrees(root):
    """`git worktree list` of root (cached 30 s), the main checkout first."""
    if time.time() - _worktrees["at"] > 30:
        r = subprocess.run(["git", "-C", str(root), "worktree", "list", "--porcelain"], capture_output=True, text=True)
        _worktrees.update(at=time.time(), list=parse_worktrees(r.stdout) if r.returncode == 0 else [root])
    return _worktrees["list"]


def parse_worktrees(text):
    return [Path(l[9:].strip()) for l in text.splitlines() if l.startswith("worktree ")]


def checkouts():
    found = (worktrees(ROOT) if ROOT else []) + list(CFG["core"]["extra_checkouts"])
    out, seen = [], set()
    for p in found:
        key = str(p.resolve()).lower()
        if key not in seen and (p / "scripts" / "dev" / "live.ps1").exists():
            seen.add(key)
            out.append(p.resolve())
    return out


def ports_of(checkout):
    f = checkout / "data" / "stack.json"
    try:
        s = json.loads(f.read_text(encoding="utf-8-sig"))
        return s["portBase"], s["ports"]
    except (OSError, ValueError, KeyError):
        return 0, dict(DEFAULT_PORTS)


def overlay_telemetry(checkout, now=None):
    """Optional overlay mod (LocalExile-Mods mods/overlay) numbers of a robot client, from the file robot.py writes
    (data\\clients\\robot\\overlay-telemetry.json; the monitor has no LECE token). None when absent or older than 10 s."""
    try:
        t = json.loads((checkout / "data" / "clients" / "robot" / "overlay-telemetry.json").read_text(encoding="utf-8"))
        if (now if now is not None else time.time()) - float(t["at"]) > 10:
            return None
        d, p = t.get("drift") or {}, t.get("packets") or {}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):  # missing, half written or malformed
        return None
    if not (isinstance(d, dict) and isinstance(p, dict)):
        return None
    return {"driftCells": d.get("lastDriftCells") if d.get("available") else None,
            "maxDriftCells": d.get("maxDriftCells") if d.get("available") else None,
            "tickMs": d.get("tickMs") if d.get("available") else None,
            # the mod refreshes its packet counts only on connect or while its Packets page is open
            "packetsPerSec": p.get("packetsPerSec") if p.get("available") else None, "packetsMaybeStale": True}


def listening_ports(connections):
    return {c.laddr.port for c in connections if c.status == psutil.CONN_LISTEN
            and c.laddr.ip in ("127.0.0.1", "0.0.0.0")}


def parse_counters(text):
    """{pid: value} summed over instances named pid_<n>_... in Get-Counter's JSON (list of {i, v})."""
    out, text = {}, (text or "").strip()
    if not text:
        return out
    data = json.loads(text)
    for row in data if isinstance(data, list) else [data]:
        m = re.search(r"pid_(\d+)_", row["i"])
        if m:
            out[int(m.group(1))] = out.get(int(m.group(1)), 0) + float(row["v"])
    return out


GPU_PS = ("$c = Get-Counter '{0}' -ErrorAction SilentlyContinue; "
          "$c.CounterSamples | ? CookedValue -gt 0 | % {{ @{{ i = $_.InstanceName; v = $_.CookedValue }} }} | ConvertTo-Json -Compress")


def gpu_loop():
    while True:
        try:
            mem = subprocess.run(["powershell", "-NoProfile", "-Command", GPU_PS.format(r"\GPU Process Memory(*)\Dedicated Usage")],
                                 capture_output=True, text=True, timeout=30).stdout
            util = subprocess.run(["powershell", "-NoProfile", "-Command", GPU_PS.format(r"\GPU Engine(*engtype_3D)\Utilization Percentage")],
                                  capture_output=True, text=True, timeout=30).stdout
            gpu.update(mem=parse_counters(mem), util=parse_counters(util), at=time.time())
        except Exception as e:  # keep the last values; shown as stale by age
            print("gpu sample failed:", e, file=sys.stderr)
        time.sleep(3)


def gpu_total():
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.used,memory.total,utilization.gpu",
                            "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5).stdout
        name, used, total, util = [x.strip() for x in r.splitlines()[0].split(",")]
        return {"name": name, "usedMb": int(used), "totalMb": int(total), "util": int(util)}
    except Exception:
        return None


class Frames:
    """Live frame times per pid from one long-running PresentMon (unelevated: Application is <unknown>, ProcessID is fine)."""
    WINDOW = 2.0

    def __init__(self):
        self.lock = threading.Lock()
        self.times = {}  # pid -> deque[(arrival, ms between presents)]

    def add(self, pid, ms, now):
        with self.lock:
            d = self.times.setdefault(pid, deque())
            d.append((now, ms))
            while d and now - d[0][0] > self.WINDOW:
                d.popleft()

    def stats(self, pid, now=None):
        now = now or time.time()
        with self.lock:
            ms = [m for t, m in self.times.get(pid, ()) if now - t <= self.WINDOW]
        if not ms:
            return {"fps": None, "low1": None}
        worst = sorted(ms)[-max(1, len(ms) // 100)]  # 1 % low over the window
        return {"fps": round(1000 / (sum(ms) / len(ms)), 1), "low1": round(1000 / worst, 1) if worst else None}

    def loop(self):
        while True:
            try:
                pm = subprocess.Popen([str(PRESENTMON), "--output_stdout", "--no_console_stats", "--session_name", "lestackmonitor",
                                       "--stop_existing_session"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
                atexit.register(pm.kill)
                cols = next(pm.stdout).strip().split(",")
                ip, im = cols.index("ProcessID"), cols.index("MsBetweenPresents")
                for line in pm.stdout:
                    f = line.split(",")
                    try:
                        self.add(int(f[ip]), float(f[im]), time.time())
                    except (ValueError, IndexError):
                        pass
            except Exception as e:
                print("presentmon failed:", e, file=sys.stderr)
            time.sleep(5)


frames = Frames()


def window_of(pid):
    found = []

    @ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
    def cb(h, _):
        p = W.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(p))
        if p.value == pid and u.IsWindowVisible(h):
            found.append(h)
        return True
    u.EnumWindows(cb, 0)
    return found[0] if found else None


def grab(h, width=SHOT_WIDTH):
    """PrintWindow (PW_CLIENTONLY|PW_RENDERFULLCONTENT, as robot/robot.py) of a background window, as JPEG bytes."""
    r = W.RECT()
    u.GetClientRect(h, ctypes.byref(r))
    w, hh = r.right, r.bottom
    if w <= 0 or hh <= 0:  # minimized
        return None
    dc = u.GetDC(h)
    mdc = g.CreateCompatibleDC(dc)
    bmp = g.CreateCompatibleBitmap(dc, w, hh)
    g.SelectObject(mdc, bmp)
    u.PrintWindow(h, mdc, 3)
    bi = (ctypes.c_uint32 * 10)(40, w, (-hh) & 0xFFFFFFFF, 1 | (32 << 16), 0, 0, 0, 0, 0, 0)
    buf = ctypes.create_string_buffer(w * hh * 4)
    g.GetDIBits(mdc, bmp, 0, hh, buf, bi, 0)
    g.DeleteObject(bmp); g.DeleteDC(mdc); u.ReleaseDC(h, dc)
    img = Image.frombuffer("RGBA", (w, hh), buf, "raw", "BGRA", 0, 1).convert("RGB")
    img.thumbnail((width, width * hh // w))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=70)
    return out.getvalue()


def shot_loop():
    while True:
        for pid in list(clients):
            try:
                h = window_of(pid)
                data = grab(h) if h else None
                if data:
                    shots[pid] = (data, time.time())
            except Exception as e:
                print("shot failed:", pid, e, file=sys.stderr)
        time.sleep(SHOT_EVERY)


def commit_charge():
    """(used MB, limit MB) of the system commit charge: the limit many clients hit first (WinError 1455, paging file)."""
    class PI(ctypes.Structure):
        _fields_ = [("cb", W.DWORD)] + [(n, ctypes.c_size_t) for n in (
            "CommitTotal", "CommitLimit", "CommitPeak", "PhysicalTotal", "PhysicalAvailable", "SystemCache", "KernelTotal",
            "KernelPaged", "KernelNonpaged", "PageSize")] + [(n, W.DWORD) for n in ("HandleCount", "ProcessCount", "ThreadCount")]
    pi = PI(cb=ctypes.sizeof(PI))
    ctypes.windll.psapi.GetPerformanceInfo(ctypes.byref(pi), pi.cb)
    return pi.CommitTotal * pi.PageSize >> 20, pi.CommitLimit * pi.PageSize >> 20


def under(path, root):
    try:
        return Path(path).resolve().is_relative_to(root.resolve())
    except (OSError, ValueError):
        return False


def sample():
    cos = checkouts()
    listening = listening_ports(psutil.net_connections("tcp4"))
    main = ROOT.resolve() if ROOT else None
    rows = {str(c): {"name": c.name + (" (main)" if c == main else ""), "path": str(c), "processes": []} for c in cos}
    other = []
    seen = set()
    for p in psutil.process_iter(["name", "exe", "create_time", "cmdline"]):
        name = p.info["name"] or ""
        exe = p.info["exe"] or ""
        if name.lower() == "dotnet.exe":  # servers run as `dotnet <checkout>\src\GameServer.X\bin\...\GameServer.X.dll`
            dll = next((a for a in p.info["cmdline"] or [] if re.search(r"GameServer\.\w+\.dll$", a)), None)
            if not dll:
                continue
            name, exe = Path(dll).stem, dll
        elif not (name.startswith("GameServer.") or name.lower() in CLIENT_EXES):
            continue
        seen.add(p.pid)
        q = procs.setdefault(p.pid, p)
        try:
            cpu = q.cpu_percent(None) / psutil.cpu_count()
            mi = q.memory_info()
            cwd = ""
            try:
                cwd = q.cwd()
            except psutil.Error:
                pass
        except psutil.Error:
            continue
        kind = "server" if name.startswith("GameServer") else "client"
        rec = {"pid": p.pid, "name": name, "kind": kind, "cpu": round(cpu, 1), "wsMb": mi.rss >> 20,
               "commitMb": getattr(mi, "private", 0) >> 20, "gpuMb": int(gpu["mem"].get(p.pid, 0)) >> 20,
               "gpuPct": round(gpu["util"].get(p.pid, 0), 1), "upS": int(time.time() - p.info["create_time"]),
               "session": Path(cwd).name if kind == "client" and cwd else ""}
        if kind == "client":
            rec.update(frames.stats(p.pid))
        h = history.setdefault(p.pid, deque(maxlen=HISTORY))
        h.append([rec["cpu"], rec["wsMb"], rec["gpuPct"], rec["gpuMb"], rec.get("fps")])
        rec["hist"] = list(h)
        home = next((c for c in sorted(cos, key=lambda c: -len(str(c)))
                     if under(exe if kind == "server" else cwd, c)), None)
        (rows[str(home)]["processes"] if home else other).append(rec)
    for pid in list(procs):
        if pid not in seen:
            del procs[pid]
            history.pop(pid, None)
            shots.pop(pid, None)
    clients[:] = [x["pid"] for r in list(rows.values()) + [{"processes": other}] for x in r["processes"] if x["kind"] == "client"]
    for c in cos:
        r = rows[str(c)]
        base, ports = ports_of(c)
        r["portBase"] = base
        r["ports"] = {k: {"port": v, "up": v in listening} for k, v in ports.items()}
        r["up"] = all(r["ports"][k]["up"] for k in ("login", "gateway") if k in r["ports"])
        r["overlay"] = overlay_telemetry(c)
        # a default-port stack answers for every checkout without a block: only claim it with own servers
        if base == 0 and not any(x["kind"] == "server" for x in r["processes"]):
            r["up"] = False
            r["portsShared"] = True
    vm = psutil.virtual_memory()
    running = []
    if RUNS and RUNS.exists():
        for d in sorted(RUNS.iterdir(), reverse=True)[:40]:
            if d.is_dir() and not (d / "report.json").exists() and time.time() - d.stat().st_mtime < 3 * 3600:
                running.append({"name": d.name, "ageS": int(time.time() - d.stat().st_ctime)})
    state.update(
        at=datetime.now().strftime("%H:%M:%S"),
        machine={"cpu": psutil.cpu_percent(None), "cores": psutil.cpu_count(), "ramUsedMb": (vm.total - vm.available) >> 20,
                 "ramTotalMb": vm.total >> 20, "commitMb": psutil.swap_memory().used >> 20, "gpu": gpu_total(),
                 "commitUsedMb": commit_charge()[0], "commitLimitMb": commit_charge()[1],
                 "gpuSampleAgeS": int(time.time() - gpu["at"]) if gpu["at"] else None},
        checkouts=sorted(rows.values(), key=lambda r: (not r["processes"], r["name"])),
        other=other, runs=running)


def sample_loop():
    while True:
        try:
            sample()
        except Exception as e:
            print("sample failed:", e, file=sys.stderr)
        time.sleep(2)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/api/state":
            body, ctype = json.dumps(state).encode(), "application/json"
        elif m := re.fullmatch(r"/shot/(\d+)\.jpg(\?.*)?", self.path):
            shot = shots.get(int(m.group(1)))
            if not shot:
                self.send_error(404)
                return
            body, ctype = shot[0], "image/jpeg"
        elif self.path in ("/", "/index.html"):
            body, ctype = (HERE / "index.html").read_bytes(), "text/html; charset=utf-8"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def self_check():
    from types import SimpleNamespace

    def connection(ip, port, status=psutil.CONN_LISTEN):
        return SimpleNamespace(laddr=SimpleNamespace(ip=ip, port=port), status=status)

    assert listening_ports([connection("127.0.0.1", 1), connection("0.0.0.0", 2),
                            connection("192.0.2.1", 3), connection("127.0.0.1", 4, psutil.CONN_ESTABLISHED)]) == {1, 2}
    assert parse_counters('[{"i":"pid_12_luid_0x0_phys_0","v":1048576},{"i":"pid_12_luid_0x1_phys_0","v":1048576},'
                          '{"i":"_total","v":5}]') == {12: 2097152}
    assert parse_counters('{"i":"pid_7_luid_0_engtype_3D","v":12.5}') == {7: 12.5}
    assert parse_counters("") == {}
    f = Frames()
    for i in range(100):
        f.add(1, 50.0 if i == 0 else 10.0, 100.0 + i * 0.01)
    assert f.stats(1, 101.0) == {"fps": round(1000 / 10.4, 1), "low1": 20.0}
    assert f.stats(2, 101.0) == {"fps": None, "low1": None}
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "data" / "clients" / "robot" / "overlay-telemetry.json"
        f.parent.mkdir(parents=True)
        assert overlay_telemetry(Path(d)) is None
        f.write_text(json.dumps({"at": 100, "drift": {"available": True, "lastDriftCells": 2, "maxDriftCells": 5, "tickMs": 33},
                                 "packets": {"available": False}}), encoding="utf-8")
        assert overlay_telemetry(Path(d), now=105) == {"driftCells": 2, "maxDriftCells": 5, "tickMs": 33,
                                                       "packetsPerSec": None, "packetsMaybeStale": True}
        assert overlay_telemetry(Path(d), now=111) is None
        for bad in ({"at": "x"}, {"at": None}, {"at": 100, "drift": 3}, [1], "x"):  # malformed: None, never an exception
            f.write_text(json.dumps(bad), encoding="utf-8")
            assert overlay_telemetry(Path(d), now=105) is None, bad
    assert parse_worktrees("worktree C:/a\nHEAD 1\nbranch x\n\nworktree C:/a/b c\ndetached\n") == [Path("C:/a"), Path("C:/a/b c")]


if __name__ == "__main__":
    self_check()
    if "--self-check" in sys.argv:
        sys.exit(print("monitor self-check ok"))
    port = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else int(CFG["monitor"]["port"])
    if not ROOT and not CFG["core"]["extra_checkouts"]:
        print("no checkouts configured ([core] checkout in devtools.toml): only processes and machine totals", file=sys.stderr)
    threading.Thread(target=gpu_loop, daemon=True).start()
    threading.Thread(target=sample_loop, daemon=True).start()
    if PRESENTMON and PRESENTMON.exists():
        threading.Thread(target=frames.loop, daemon=True).start()
    else:
        print("no PresentMon ([monitor] presentmon): FPS columns stay empty", file=sys.stderr)
    threading.Thread(target=shot_loop, daemon=True).start()
    print(f"stack monitor on http://127.0.0.1:{port}/", flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
