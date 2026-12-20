"""Offline session file and readiness checks."""
import json
import os
import tempfile
import threading
from pathlib import Path
from unittest.mock import Mock, patch

import psutil
import auto_run
import robot

with tempfile.TemporaryDirectory() as td:
    base = Path(td)
    checkout = base / "checkout"
    (checkout / "Client").mkdir(parents=True)
    src = checkout / "Client" / "gateway_list.txt"
    folder = base / "clients" / "robot"
    dst = folder / "gateway_list.txt"

    def write(path, data, mtime):
        path.write_bytes(data)
        os.utime(path, (mtime, mtime))

    write(src, b"first gateway list\r\n", 1000)
    robot.sync_gateway_list(checkout, folder)
    assert dst.read_bytes() == src.read_bytes() and dst.stat().st_mtime == 1000

    # stale, same size, different content (new mtime): copied
    write(src, b"other gateway list\r\n", 2000)
    robot.sync_gateway_list(checkout, folder)
    assert dst.read_bytes() == src.read_bytes() and dst.stat().st_mtime == 2000

    # stale, same size and mtime, different content: still copied
    old = dst.read_bytes()
    write(src, b"other gateway lisd\r\n", 2000)
    assert len(src.read_bytes()) == len(old) and src.read_bytes() != old
    robot.sync_gateway_list(checkout, folder)
    assert dst.read_bytes() == src.read_bytes()

    # hard-linked stale copy: dst is replaced, other link keeps its data
    other = folder / "other.txt"
    dst.unlink()
    write(other, b"keep me\r\n", 1500)
    os.link(other, dst)
    write(src, b"fresh after link\r\n", 3000)
    robot.sync_gateway_list(checkout, folder)
    assert dst.read_bytes() == b"fresh after link\r\n" and dst.stat().st_mtime == 3000
    assert other.read_bytes() == b"keep me\r\n" and not os.path.samefile(dst, other)

    # samefile (hard link to source): left alone, same inode
    dst.unlink()
    os.link(src, dst)
    before = dst.stat().st_ino
    robot.sync_gateway_list(checkout, folder)
    assert os.path.samefile(src, dst) and dst.stat().st_ino == before and dst.read_bytes() == src.read_bytes()

r = Mock()
r.control.ready.side_effect = [TimeoutError, {}]
with patch.dict(os.environ, ROBOT_READY="auto"), patch.object(robot.time, "sleep") as sleep:
    robot.Robot.wait_ready(r)
    sleep.assert_called_once_with(0.25)
    assert r.sink.call_count == 2
    r.control.ready.side_effect = TimeoutError
    clock = iter([0])
    with patch.object(robot.time, "monotonic", side_effect=lambda: next(clock, 61)):
        try:
            robot.Robot.wait_ready(r)
        except robot.RobotError:
            pass
        else:
            raise AssertionError("missing readiness timeout")
    os.environ["ROBOT_READY"] = "fixed"
    sleep.reset_mock()
    robot.Robot.wait_ready(r)
    assert sleep.call_count == 20

# A native status probe can return success after the deadline.
clock = Mock(return_value=0)
with patch.dict(os.environ, ROBOT_READY="auto"), patch.object(robot.time, "monotonic", clock):
    r.control.ready.side_effect = lambda timeout: setattr(clock, "return_value", 61)
    try:
        robot.Robot.wait_ready(r)
    except robot.RobotError:
        pass
    else:
        raise AssertionError("late readiness accepted")

# Simulate a blocked native call with just a fraction of the budget left.
release = threading.Event()
clock = iter([0])
with patch.dict(os.environ, ROBOT_READY="auto"), patch.object(robot.time, "monotonic", side_effect=lambda: next(clock, 59.95)):
    def busy():
        if not release.wait(2):
            raise AssertionError("readiness did not time out before the busy RPC returned")

    r.control.rpc.side_effect = [RuntimeError(robot.NO_FRAME), None]
    robot.patient_rpc(r.control, r.log, busy)
    r.control.ready.side_effect = lambda timeout: r.control.rpc("status")
    try:
        robot.Robot.wait_ready(r)
    except robot.RobotError:
        pass
    else:
        raise AssertionError("blocked readiness probe outlived its budget")
    finally:
        release.set()

# Only synthetic PIDs and mocked commands. A failed stop must never restore a live database.
for failure in ("client", "server", "launcher", "unknown", "remaining", "ok"):
    with tempfile.TemporaryDirectory() as td, patch.object(auto_run, "RUNS", Path(td)), \
            patch.object(auto_run, "load") as load, patch.object(auto_run, "Robot") as make, \
            patch.object(robot.subprocess, "run") as command, patch.object(robot.time, "sleep"), \
            patch.object(psutil, "Process") as process:
        sc = load.return_value
        sc.STEPS = []
        sc.CHECKOUT = None
        command.return_value.stdout = ""
        r = make.return_value
        r.checkout, r.render_ms = td, 0
        r.started, r.pid, r.server_pids = True, 101, [102]
        r.launch_pending = failure == "unknown"
        if r.launch_pending:
            r.pid = None
            r.start.side_effect = robot.RobotError("no PID")
        r.stop.side_effect = lambda: robot.Robot.stop(r)
        r.ps.return_value.returncode = int(failure == "launcher")
        r.own_servers.return_value = [103] if failure == "remaining" else []
        process.return_value.wait.side_effect = {
            "client": [psutil.TimeoutExpired(30)], "server": [None, psutil.AccessDenied(102)],
            "launcher": [None, None], "remaining": [None, None], "unknown": [None],
            "ok": [psutil.NoSuchProcess(101), None],
        }[failure]
        code, report, directory = auto_run.run("synthetic")
        assert json.loads((directory / "report.json").read_text()) == report
        assert (code == 0) == (report["result"] == "pass") == (failure == "ok"), failure
        assert sc.finish.called == r.restore_stack_json.called == (failure == "ok"), failure
print("robot session checks ok")
