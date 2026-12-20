"""Offline session file and readiness checks."""
import os
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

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
    with patch.object(robot.time, "monotonic", side_effect=[0, 61]):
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
print("robot session checks ok")
