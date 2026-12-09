# Self-check for Robot.close_exception, no game needed: a child python shows a message box (MB_OK: closes on
# WM_CLOSE; MB_YESNO: ignores WM_CLOSE, so the "client" must be killed). Run: python robot\selftest_exception.py
import subprocess, sys, tempfile, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import robot

out = Path(tempfile.mkdtemp(prefix="robot-exc-selftest-"))
for style, want_killed in ((0x0, False), (0x4, True)):  # MB_OK, MB_YESNO
    p = subprocess.Popen([sys.executable, "-c",
        f"import ctypes; ctypes.windll.user32.MessageBoxW(0, 'Buffer Underflow', 'Exception', {style} | 0x40000)"])
    r = object.__new__(robot.Robot)
    r.pid, r.run_dir, r.log, r.lece = p.pid, out, print, None
    for _ in range(40):
        if r.exception_window():
            break
        time.sleep(0.25)
    text = r.close_exception(timeout=3)
    assert text and "Buffer Underflow" in text, text
    time.sleep(1)
    assert p.poll() is not None, "message box process still running"
    killed = p.returncode != 0
    assert killed == want_killed, (style, p.returncode)
    assert (out / "exception-window.png").exists()
    print("ok", hex(style), text, "rc", p.returncode)
print("selftest_exception: ok")
