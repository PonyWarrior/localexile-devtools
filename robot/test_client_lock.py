"""Race two owners for one synthetic client. No checkout or game required."""
import os
import subprocess
import tempfile
from pathlib import Path

with tempfile.TemporaryDirectory() as d:
    root = Path(d)
    config = root / "devtools.toml"
    config.write_text('[clients]\nlock = true\nlock_dir = "locks"\n[clients.agents]\nA = "."\n')

    def run(action, owner):
        return subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                                 Path(__file__).with_name("client-lock.ps1"), action, "-Owner", owner,
                                 "-WaitMinutes", "0"], env=dict(os.environ, LOCALEXILE_DEVTOOLS_CONFIG=str(config)))

    takes = {owner: run("take", owner) for owner in ("one", "two")}
    results = {owner: p.wait(timeout=30) for owner, p in takes.items()}
    assert sorted(results.values()) == [0, 1], results
    winner = next(owner for owner, code in results.items() if not code)
    lock = root / "locks" / "client-A.lock"
    assert (lock / "claim").is_file()
    assert (lock / "owner.txt").read_text(encoding="utf-8-sig").startswith(winner + " since ")
    assert run("release", winner).wait(timeout=30) == 0
    assert not lock.exists()
