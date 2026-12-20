"""Offline load-test shutdown checks."""
import io
import json
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

import loadtest

for exits in ([0, 0], [1, 0, 2], [None, 3, 0]):
    children = []
    for i, code in enumerate(exits, 1):
        child = Mock(stdout=io.StringIO(f"READY {i}\n"))
        child.poll.return_value = None
        child.wait.side_effect = [subprocess.TimeoutExpired("hold.py", 90), -1] if code is None else [code]
        children.append(child)
    with tempfile.TemporaryDirectory() as td, patch.multiple(loadtest, OUT=Path(td), MAIN=Path(td),
            state=Mock(return_value={"checkouts": []}), worktree=lambda i: Path(f"lt-{i:02d}"),
            snapshot=lambda state, pids: dict.fromkeys(("cpu", "ramUsedMb", "commitUsedMb", "vramUsedMb",
                "gpuUtil", "clientWsMb", "serverWsMb", "serverCpu"), 0) |
                dict(fps=dict.fromkeys(pids), ramTotalMb=1, commitLimitMb=1, vramTotalMb=1)), \
            patch.dict(loadtest.CFG["clients"], lock=False), patch.object(loadtest.time, "sleep"), \
            patch.object(subprocess, "Popen", side_effect=children), \
            patch("sys.argv", ["loadtest.py", "--max", str(len(exits)), "--settle", "1"]):
        status = loadtest.main()
        result = json.loads((Path(td) / "result.json").read_text())
        failed = [i for i, code in enumerate(exits, 1) if code != 0]
        assert bool(status) == bool(failed)
        assert "without a limit" in result["loadVerdict"]
        assert ("stopped " in (Path(td) / "log.txt").read_text()) == (not failed)
        assert len(result["steps"]) == len(exits)
        assert ("without a limit" in result["verdict"]) == (not failed)
        assert len(result["shutdownFailures"]) == len(failed)
        for i, child in enumerate(children, 1):
            child.stdin.close.assert_called_once()
            assert child.wait.called and child.kill.called == (exits[i - 1] is None)
            if i in failed:
                reason = "90 s" if exits[i - 1] is None else f"exit {exits[i - 1]}"
                assert any(f"lt-{i:02d}" in msg and reason in msg for msg in result["shutdownFailures"])
print("loadtest checks ok")
