"""Offline test of robot.Lece and the Robot LECE paths against a fake LECE 1.5 control plane (starts no game).
python robot/test_lece.py"""
import base64, io, json, os, socket, sys, tempfile, threading, time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import robot

TOKEN = "t" * 64
seen = []
MOD = {"on": False, "visible": False, "via": "overlay_bridge", "reply": True,  # fake overlay mod (LocalExile-Mods mods/overlay)
       "results": [{"utc": "2000-01-01T00:00:00.0000000Z", "command": "/old", "ok": True, "lines": ["stale"]}]}
buf = io.BytesIO()
Image.new("RGB", (32, 16), (10, 200, 30)).save(buf, "PNG")
PNG = base64.b64encode(buf.getvalue()).decode()


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def auth(self):
        assert "Origin" not in self.headers
        if self.headers.get("Authorization") != f"Bearer {TOKEN}":
            self.reply(401, {"ok": False, "error": "unauthorized"})
            return False
        return True

    def do_GET(self):
        if not self.auth():
            return
        if self.path == "/health":
            self.reply(200, {"ok": True, "sdkVersion": "1.5.0", "overlayVisible": MOD["visible"]})
        elif self.path.startswith("/entities"):
            MOD["entities"], MOD["polls"] = self.path, MOD.get("polls", 0) + 1
            if "prefix=" not in self.path:
                return self.reply(400, {"error": "invalid_prefix"})
            ents = [{"id": 7, "path": "Metadata/Projectiles/Fireball", "kind": "ClientOnly", "gridX": MOD["polls"], "gridY": 4}]
            if "prefix=Metadata%2FProjectiles%2F" not in self.path:  # an old LECE: prefix ignored
                ents.append({"id": 8, "path": "Metadata/Characters/Int/Int", "kind": "Player", "gridX": 1, "gridY": 1})
            self.reply(200, {"count": len(ents), "entities": ents})
        elif self.path in ("/results", "/drift", "/packets"):
            if not MOD["on"]:
                return self.reply(200, {"available": False, "action": self.path[1:], "reason": "mod_action_not_registered"})
            self.reply(200, {"available": True, "results": MOD["results"]} if self.path == "/results" else
                       {"available": True, "lastDriftCells": 1.5, "tickMs": 33} if self.path == "/drift" else
                       {"available": True, "packetsPerSec": 12, "outgoing": [0] * 128})

    def do_POST(self):
        if not self.auth():
            return
        if self.headers.get("Content-Type") != "application/json":
            return self.reply(415, {"ok": False})
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        seen.append((self.path, body))
        if self.path == "/screenshot":
            self.reply(200, {"ok": True, "bytes": 1, "pngBase64": PNG})
        elif self.path == "/wait":
            if body["condition"] == "handshake":
                return self.reply(503, {"ok": False, "error": "game_thread_timeout"})
            if body.get("value") in ("drop", "early-drop"):  # LECE 1.5.0: a timed-out area wait closes without answer
                time.sleep(body["timeoutMs"] / 1000 if body["value"] == "drop" else 0)
                self.close_connection = True
                return
            self.reply(200, {"ok": True, "matched": body["condition"] == "in_game"
                             or (body["condition"] == "overlay_hidden" and not MOD["visible"])})
        elif self.path == "/input":
            self.reply(200, {"ok": True})
        elif self.path == "/overlay":
            MOD["visible"] = bool(body.get("visible"))
            self.reply(200, {"ok": True, "visible": MOD["visible"]})
        elif self.path == "/action/cmd":
            if not MOD["on"]:
                return self.reply(200, {"available": False, "reason": "mod_action_not_registered"})
            cmd = body["command"]
            utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f") + "0Z"  # 7 digits like .NET "O"
            if MOD["reply"]:
                MOD["results"].insert(0, {"utc": utc, "command": cmd, "ok": "blocked" not in cmd, "lines": ["done " + cmd]})
            self.reply(200, {"ok": True, "queued": cmd, "via": MOD["via"]})


srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
port = srv.server_address[1]

# a proxy in the environment must never see the request (it would get the bearer token)
os.environ.update(HTTP_PROXY="http://127.0.0.1:9", http_proxy="http://127.0.0.1:9")
for k in ("NO_PROXY", "no_proxy"):
    os.environ.pop(k, None)
assert robot.Lece(port, "wrong").health()["status"] == 401
lece = robot.Lece(port, TOKEN)
assert robot.lece_version_ok(lece.health())
assert robot.port_listening(port)
with socket.socket() as s:  # a non-HTTP listener: health() is None, no exception
    s.bind(("127.0.0.1", 0))
    s.listen()
    threading.Thread(target=lambda: s.accept()[0].sendall(b"garbage\r\n\r\n"), daemon=True).start()
    assert robot.Lece(s.getsockname()[1], TOKEN).health() is None

r = robot.Robot.__new__(robot.Robot)  # no checkout, no client: only the LECE paths
r.lece, r.owner, r.checkout, r.pid, r.hwnd, r.log = lece, "", Path("."), None, None, print
r.overlay_mod, r.run_dir, r.overlay_cmd_unsafe, r._tel = False, None, None, None
r.own = lambda: None
r.check_alive = lambda: None
r.render_ms = 500
with patch.object(robot.time, "sleep") as sleep:
    img = r.shot()
    sleep.assert_called_once_with(0.55)
r.render_ms = 0
env = {"ROBOT_MODE": "1", "LECE_IDLE_SLEEP_MS": "20"}
robot.render_settings(env, False)
assert env["LECE_RENDER_INTERVAL_MS"] == "500" and env["LECE_IDLE_SLEEP_MS"] == "20"
robot.render_settings(env, True)
assert env == {"ROBOT_MODE": "1"}
with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, ROBOT_CONFIG="vsync=On;framerate_limit=80"):
    cfg = robot.capped_config(robot.HERE / "robot_Config.ini", 30, Path(d) / "config.ini").read_text()
    assert "vsync=On" in cfg and "framerate_limit=30" in cfg
assert img.size == (32, 16) and img.getpixel((0, 0)) == (10, 200, 30)
r.key("I", hold=0)
r.type("a\u00e9\U0001F600")
r.hover(5, 6)
r._click(7, 8, "right")
n = len(seen)
r._ctrl_click(9, 10)
ctrl = [(b.get("kind"), b.get("code")) for p, b in seen[n:]]
assert ctrl[0] == ("keydown", 0x11) and ctrl[-1] == ("keyup", 0x11) and ("mousedown", 1) in ctrl, ctrl
got = r.track_entities("Metadata/Projectiles/", 0.2)
assert got[7]["path"].endswith("/Fireball") and got[7]["cells"][-1][1:] == (MOD["polls"], 4) and len(got[7]["cells"]) > 1, got
assert MOD["entities"] == "/entities?limit=4096&prefix=Metadata%2FProjectiles%2F", MOD["entities"]
try:
    r.track_entities("Metadata/Monsters/", 0.2)
    raise AssertionError("an ignored prefix must raise")
except robot.RobotError:
    pass
r.lece = None  # the window backend cannot hold Ctrl for the game
try:
    r._ctrl_click(9, 10)
    raise AssertionError("Ctrl+click without LECE must raise")
except robot.RobotError:
    pass
r.lece = lece
assert r.wait_state("in_game") and not r.wait_state("area", "x", timeout=0.01)
paths = [(p, b.get("kind"), b.get("code")) for p, b in seen]
assert ("/input", "keydown", 0x49) in paths and ("/input", "keyup", 0x49) in paths
chars = [b["code"] for p, b in seen if b.get("kind") == "char"]
assert chars == [0x61, 0xE9, 0xD83D, 0xDE00], chars
assert ("/input", "mousedown", 2) in paths and ("/input", "move", None) in paths
assert seen[-1][1] == {"condition": "area", "timeoutMs": 50, "value": "x"}, seen[-1]
r.wait_state("area", 12, timeout=0.01)
assert seen[-1][1]["value"] == "12", seen[-1]
lece.sdk = "1.5.0"  # the ClientExtender#26 workaround applies to this version only
assert r.wait_state("area", "drop", timeout=0.2) is False  # dropped at the deadline: not matched
for sdk, cond, val, t in (("1.5.0", "area", "early-drop", 5), ("1.5.0", "overlay_hidden", "drop", 0.2),
                          ("1.5.1", "area", "drop", 0.2)):
    lece.sdk = sdk  # an early drop, a condition outside the bug, or a fixed LECE: a real error
    try:
        r.wait_state(cond, val, timeout=t)
        raise AssertionError(f"a drop must raise: {sdk} {cond} {val}")
    except robot.LECE_ERRORS:
        pass
for bad in (("nope",), ("handshake",)):  # unknown condition, 503: errors, not "not matched"
    try:
        r.wait_state(*bad)
        raise AssertionError(f"wait_state{bad} must raise")
    except robot.RobotError as e:
        assert TOKEN not in str(e)
assert [b for p, b in seen if p == "/screenshot"][0]["includeOverlay"] is True
r.connect_lece(lece, timeout=2)
assert r.lece is lece
r.lece = None
robot.BACKEND = "auto"
r.connect_lece(robot.Lece(port, "wrong"), timeout=2)  # 401 -> falls back to window, no exception
assert r.lece is None
robot.BACKEND = "lece"
try:
    r.connect_lece(robot.Lece(port, "wrong"), timeout=2)
    raise AssertionError("backend lece must refuse")
except robot.RobotError as e:
    assert TOKEN not in str(e) and "wrong" not in str(e), e

r.request = lambda req: req  # chat's reply wait: default left to client_control, wait=0 passed through
assert robot.Robot.chat(r, "/x") == {"command": "command", "text": "/x"}
assert robot.Robot.chat(r, "/x", wait=0)["wait"] == 0
del r.request

class _Busy:  # patient_rpc: a command cancelled for want of a client frame is re-sent; other errors are not
    def __init__(self, fails, msg="Error: No client frame within 5 seconds; command cancelled"):
        self.fails, self.msg, self.calls = fails, msg, 0

    def rpc(self, op, **kw):
        self.calls += 1
        if self.fails:
            self.fails -= 1
            raise RuntimeError(self.msg)
        return {"op": op}


c = robot.patient_rpc(_Busy(2), print)
assert c.rpc("status") == {"op": "status"} and c.calls == 3 and c.no_frame_retries == 2
c = robot.patient_rpc(_Busy(1, "Chat requires an active area"), print)
try:
    c.rpc("chat")
    raise AssertionError("other errors must raise at once")
except RuntimeError:
    assert c.calls == 1


def _dead():
    raise robot.Crash("client pid 1 is gone")


c = robot.patient_rpc(_Busy(5), print, _dead)
try:
    c.rpc("status")
    raise AssertionError("a dead client must raise Crash")
except robot.Crash:
    assert c.calls == 1


# ---- optional overlay mod adapter ----
robot.BACKEND = "auto"
r.lece, r.chat = lece, lambda t: {"chat": t}
r.detect_overlay_mod()
assert r.overlay_mod is False  # mod_action_not_registered
assert r.setup_cmd("goto town") == {"via": "chat", "result": {"chat": "/goto town"}}
with tempfile.TemporaryDirectory() as d:
    r.checkout, r.run_dir = Path(d), Path(d)
    (Path(d) / "data" / "clients" / robot.SESSION).mkdir(parents=True)
    MOD["on"] = True
    r.detect_overlay_mod()
    assert r.overlay_mod is True
    MOD["visible"] = True
    r.shot()
    assert MOD["visible"] is False, "shot() must hide the overlay first"
    assert [b for p, b in seen if p == "/screenshot"][-1]["includeOverlay"] is False  # HUD strip / toasts stay out
    late = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f") + "0Z"  # a late reply to an earlier identical command
    MOD["results"].insert(0, {"utc": late, "command": "/goto town", "ok": False, "lines": ["late"]})
    assert r.setup_cmd("/goto town") == {"via": "overlay_bridge", "lines": ["done /goto town"]}
    try:
        r.setup_cmd("blocked thing", timeout=1)
        raise AssertionError("a failed setup command must raise")
    except robot.RobotError as e:
        assert "done /blocked thing" in str(e)
    MOD["via"] = "chat_fallback"
    try:
        r.setup_cmd("x", timeout=1)
        raise AssertionError("chat_fallback must raise")
    except robot.RobotError as e:
        assert "may have run" in str(e), e
    MOD["via"], MOD["reply"] = "overlay_bridge", False
    try:
        r.setup_cmd("slow", timeout=0.5)
        raise AssertionError("no reply must raise")
    except robot.RobotError as e:
        assert "no reply" in str(e), e
    MOD["reply"] = True
    try:
        r.setup_cmd("goto town", timeout=1)
        raise AssertionError("after a timeout setup_cmd through the mod must be refused")
    except robot.RobotError as e:
        assert "refused" in str(e), e
    for k in ("Insert", "Home"):
        try:
            r.key(k)
            raise AssertionError(f"{k} must be refused")
        except robot.RobotError:
            pass
    diag_text = r.overlay_diagnostics().read_text(encoding="utf-8")
    assert TOKEN not in diag_text
    diag = json.loads(diag_text)
    assert diag["drift"]["tickMs"] == 33 and diag["packets"]["packetsPerSec"] == 12 and diag["results"]["results"]
    t = robot.time.time() + 5
    while not r.telemetry_file.exists() and robot.time.time() < t:
        robot.time.sleep(0.1)
    tel = json.loads(r.telemetry_file.read_text(encoding="utf-8"))
    assert tel["drift"]["lastDriftCells"] == 1.5 and tel["packets"]["packetsPerSec"] == 12 and TOKEN not in json.dumps(tel)
    assert "outgoing" not in tel["packets"]
    r._stop_telemetry()  # what stop() does: joins the thread, removes the file
    assert not r.telemetry_file.exists() and r._tel is None
srv.shutdown()
print("lece fake test ok")
