"""One load-test instance: start <checkout>'s stack and robot client ([robot] fps), log the [game] character in,
then idle.

python hold.py <checkout>   prints READY <client pid> or FAILED <reason>; stays alive until its stdin closes, then stops
what it started (Robot.stop: nothing if the start was refused). Multi-client mode: needs ROBOT_LOCK_OWNER = holder of
<checkout>\\Client's lock.
"""
import sys, threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "robot"))
import robot

r = robot.Robot(Path(sys.argv[1]), log=lambda *a: print(*a, file=sys.stderr, flush=True))
try:
    r.start()
    r.login()
    print("READY", r.pid, flush=True)
except Exception as e:
    print("FAILED", repr(e)[:400].replace("\n", " "), flush=True)
done = threading.Event()  # stdin closed = the caller wants this instance stopped (a kill would skip r.stop())
threading.Thread(target=lambda: (sys.stdin.read(), done.set()), daemon=True).start()
try:
    while not done.wait(5):
        r.check_alive()
except robot.Crash as e:
    print("CRASHED", repr(e)[:400], flush=True)
finally:
    r.stop()
