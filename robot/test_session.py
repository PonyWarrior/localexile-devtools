"""Offline session file and readiness checks."""
import json
import os
import subprocess
import tempfile
import threading
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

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

# Hold each launch stage past the remaining budget, then let the old worker finish after replacement.
for stage in ("construct", "enter", "fixed", "native"):
    r = MagicMock(control=None, pid=101, hwnd=None)
    manager = r.cc.ClientControl.return_value
    control = manager.__enter__.return_value
    release, disposed = threading.Event(), threading.Event()
    manager.close.side_effect = manager.__exit__.side_effect = lambda *args: disposed.set()

    def block(*args):
        assert release.wait(2), stage
        return manager if stage == "construct" else control

    target = {"construct": r.cc.ClientControl, "enter": manager.__enter__,
              "fixed": r.sink, "native": r.sink}[stage]
    target.side_effect = block
    with patch.dict(os.environ, ROBOT_READY="fixed" if stage == "fixed" else "auto"), \
            patch.object(robot.time, "monotonic", return_value=59.9):
        try:
            robot.Robot.wait_ready(r, 0)
        except robot.RobotError as e:
            assert "60 s" in str(e) and target.called
        else:
            raise AssertionError(stage)
            assert r.control is None
            try:
                robot.Robot.start(r)
            except robot.RobotError as pending:
                assert "worker still running" in str(pending)
            else:
                raise AssertionError("restart during pending readiness")
        finally:
            replacement = Mock()
            r.control, r.pid = replacement, 202
            release.set()
        r._pending_ready.join(timeout=1)
        assert disposed.is_set() and not r._pending_ready.is_alive(), stage
        assert r.control is replacement and not replacement.mock_calls
        assert not control.ready.called and r.sink.call_count == int(stage in ("fixed", "native"))
        assert manager.__exit__.call_count == int(stage != "construct")
        if stage == "construct":
            manager.__enter__.assert_not_called()

# Serial variants share files. Continue after a clean stop, never after uncertain shutdown.
for result, status, count in (("shutdown failed: no PID", 2, 1), ("pass", 0, 2), ("fail", 1, 2), (None, 1, 1)):
    with tempfile.TemporaryDirectory() as td, patch.object(auto_run, "LOCK_DIR", Path(td)), \
            patch.object(auto_run, "load") as load, patch.object(subprocess, "Popen") as start, \
            patch("sys.argv", ["auto_run.py", "synthetic", "--ab", "--serial"]):
        load.return_value.VARIANTS = ["off"]
        start.return_value.stdout = [f"result: {result} -> synthetic\n"] if result else []
        start.return_value.returncode = status
        try:
            auto_run.main()
        except SystemExit as e:
            assert e.code == status
        else:
            raise AssertionError("missing A/B exit")
        assert start.call_count == count, result

# Only synthetic PIDs and mocked commands. A failed stop must never restore a live database.
for failure in ("client", "server", "launcher", "unknown", "late", "remaining", "ok"):
    with tempfile.TemporaryDirectory() as td, patch.object(auto_run, "RUNS", Path(td)), \
            patch.object(auto_run, "load") as load, patch.object(auto_run, "Robot") as make, \
            patch.object(robot.subprocess, "run") as command, patch.object(robot.time, "sleep"), \
            patch.object(psutil, "Process") as process, patch.object(robot, "BACKEND", "window"), \
            patch.object(robot, "sync_gateway_list"), patch.object(robot, "capped_config"), \
            patch.object(robot.time, "monotonic", return_value=0) as clock, \
            patch.dict(os.environ, ROBOT_READY="auto", ROBOT_NOFRAME_RETRY="0"):
        sc = load.return_value
        sc.STEPS = []
        sc.CHECKOUT = None
        r = make.return_value
        r.checkout, r.pid, r.launch_pending, r._pending_ready = Path(td), None, False, None
        r.ps.return_value.stdout, r.ps.return_value.stderr = "servers up", ""
        r.logs = {"native": "", "managed": ""}
        r.own_servers.side_effect = [[102], [103] if failure == "remaining" else []]
        r.grep.return_value = []
        r.start.side_effect = lambda: robot.Robot.start(r)
        r.wait_ready.side_effect = lambda *args: robot.Robot.wait_ready(r, *args)

        def launch(args, **kwargs):
            if "game:open" not in args:
                return Mock(stdout="")
            if failure == "unknown":
                raise subprocess.TimeoutExpired(args, 60)
            clock.return_value = 55
            control = r.cc.ClientControl.return_value.__enter__.return_value
            control.ready.side_effect = lambda timeout: setattr(clock, "return_value", 61 if failure == "late" else 56)
            return Mock(stdout='{"ok": true, "result": {"pid": 101}}')

        command.side_effect = launch
        r.stop.side_effect = lambda: robot.Robot.stop(r)
        r.ps.return_value.returncode = int(failure == "launcher")
        process.return_value.wait.side_effect = {
            "client": [psutil.TimeoutExpired(30)], "server": [None, psutil.AccessDenied(102)],
            "launcher": [None, None], "remaining": [None, None], "unknown": [None],
            "late": [None, None], "ok": [psutil.NoSuchProcess(101), None],
        }[failure]
        code, report, directory = auto_run.run("synthetic")
        if failure == "unknown":
            call = next(c for c in command.call_args_list if "game:open" in c.args[0])
            assert call.kwargs.get("timeout") == 60
            assert r.launch_pending and r.pid is None and report["result"].startswith("shutdown failed:")
            assert "game:open timed out" in (directory / "run.log").read_text()
        if failure == "late":
            assert code == 2 and "60 s" in report["result"]
        assert json.loads((directory / "report.json").read_text()) == report
        assert (code == 0) == (report["result"] == "pass") == (failure == "ok"), failure
        assert sc.finish.called == r.restore_stack_json.called == (failure in ("ok", "late")), failure
print("robot session checks ok")
