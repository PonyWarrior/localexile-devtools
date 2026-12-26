"""Unit tests for tools/robot/robot_bridge_client.py."""

from __future__ import annotations

import json
from pathlib import Path
import socket
import sys
import threading
import unittest

ROBOT_DIR = Path(__file__).resolve().parents[1]
if str(ROBOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROBOT_DIR))

from robot_bridge_client import RobotBridgeClient, RobotBridgeError


class _MockBridgeServer:
    def __init__(self) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.port = int(self.sock.getsockname()[1])
        self.received: list[dict] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._next_raw_response: bytes | None = None

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        try:
            self.sock.close()
        except OSError:
            pass
        self._thread.join(timeout=2.0)

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except OSError:
                break
            with conn:
                buf = b""
                while not self._stop.is_set():
                    try:
                        chunk = conn.recv(4096)
                    except OSError:
                        break
                    if not chunk:
                        break
                    buf += chunk
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        req = json.loads(line.decode("utf-8"))
                        self.received.append(req)
                        if self._next_raw_response is not None:
                            conn.sendall(self._next_raw_response)
                            self._next_raw_response = None
                            continue
                        cmd = req.get("cmd")
                        if cmd == "ping":
                            resp = {"ok": True, "pid": 4321, "hwnd": 999, "trace_enabled": True}
                        elif cmd == "query_ui":
                            resp = {"ok": True, "window": {"width": 1920, "height": 1080, "focused": True}}
                        elif cmd == "query_atlas_nodes":
                            ids = req.get("graph_ids")
                            nodes = [{"graph_id": 14907, "screen_x": 640, "screen_y": 360, "allocated": True,
                                      "kind": "notable", "override_id": 0, "mastery_effect_id": 0}]
                            if ids is not None:
                                nodes = [n for n in nodes if n["graph_id"] in ids]
                            resp = {"ok": True, "populated": True, "nodes": nodes, "count": len(nodes)}
                        elif cmd == "query_tooltip":
                            resp = {"ok": True, "populated": True, "title": "Shaping the Skies",
                                    "subtitle": "Notable", "lines": ["+15% Quantity — ★"], "timestamp_ms": 123}
                        elif cmd == "query_atlas_summary":
                            resp = {"ok": True, "populated": True, "lines": ["+10% Kirac"], "stat_count": 1,
                                    "timestamp_ms": 456}
                        else:
                            resp = {"ok": True}
                        conn.sendall((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))


class RobotBridgeClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.server = _MockBridgeServer()
        self.server.start()

    def tearDown(self) -> None:
        self.server.stop()

    def test_invalid_port_rejected(self) -> None:
        with self.assertRaises(ValueError):
            RobotBridgeClient(0)
        with self.assertRaises(ValueError):
            RobotBridgeClient(80)
        with self.assertRaises(ValueError):
            RobotBridgeClient(70000)

    def test_all_commands_roundtrip(self) -> None:
        with RobotBridgeClient(self.server.port) as cli:
            self.assertEqual(cli.ping()["pid"], 4321)
            self.assertTrue(cli.move(100, 200)["ok"])
            self.assertTrue(cli.click(300, 400, button="right", hold_ms=50)["ok"])
            self.assertTrue(cli.key(0x47, hold_ms=25)["ok"])
            self.assertTrue(cli.text("/hideout", enter=True)["ok"])
            self.assertTrue(cli.trace_dump()["ok"])
            self.assertEqual(cli.query_ui()["window"]["width"], 1920)
            self.assertEqual(cli.query_atlas_nodes()["count"], 1)
            self.assertEqual(cli.query_atlas_nodes([65101])["count"], 0)
            self.assertEqual(cli.query_tooltip()["lines"], ["+15% Quantity — ★"])
            self.assertEqual(cli.query_atlas_summary()["stat_count"], 1)

        cmds = [r["cmd"] for r in self.server.received]
        self.assertEqual(cmds, [
            "ping", "move", "click", "key", "text", "trace_dump",
            "query_ui", "query_atlas_nodes", "query_atlas_nodes",
            "query_tooltip", "query_atlas_summary",
        ])
        self.assertEqual(self.server.received[2], {"cmd": "click", "x": 300, "y": 400, "button": "right", "hold_ms": 50})
        self.assertEqual(self.server.received[4], {"cmd": "text", "value": "/hideout", "enter": True})
        self.assertEqual(self.server.received[8], {"cmd": "query_atlas_nodes", "graph_ids": [65101]})

    def test_invalid_json_raises(self) -> None:
        self.server._next_raw_response = b"{bad json\n"
        with RobotBridgeClient(self.server.port) as cli:
            with self.assertRaises(RobotBridgeError):
                cli.ping()


if __name__ == "__main__":
    unittest.main()
