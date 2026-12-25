"""Stdlib-only client for the LECE localhost Robot RPC Bridge & UI Inspector."""

from __future__ import annotations

import json
import socket
from typing import Any, Sequence


class RobotBridgeError(RuntimeError):
    """Raised when the robot bridge returns an error or invalid response."""


class RobotBridgeClient:
    """Persistent TCP JSON-lines client for 127.0.0.1:<port>."""

    def __init__(self, port: int, host: str = "127.0.0.1", timeout: float = 5.0) -> None:
        if not isinstance(port, int) or isinstance(port, bool) or not (1024 <= port <= 65535):
            raise ValueError(f"port must be an integer in [1024, 65535], got {port!r}")
        self.host = host
        self.port = port
        self.timeout = timeout
        self._sock: socket.socket | None = None
        self._buf = bytearray()

    def __enter__(self) -> "RobotBridgeClient":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            finally:
                self._sock = None
                self._buf.clear()

    def _ensure_connected(self) -> socket.socket:
        if self._sock is None:
            sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
            sock.settimeout(self.timeout)
            self._sock = sock
        return self._sock

    def _read_line(self, sock: socket.socket) -> bytes:
        while True:
            nl = self._buf.find(b"\n")
            if nl != -1:
                line = bytes(self._buf[:nl])
                del self._buf[: nl + 1]
                return line
            chunk = sock.recv(4096)
            if not chunk:
                raise ConnectionError("robot bridge closed the connection")
            self._buf.extend(chunk)

    def send(self, payload: dict[str, Any]) -> dict[str, Any]:
        wire = (json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
        sock = self._ensure_connected()
        try:
            sock.sendall(wire)
            raw = self._read_line(sock)
        except OSError:
            self.close()
            raise
        try:
            resp = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RobotBridgeError(f"invalid JSON response from bridge: {exc}") from exc
        if not isinstance(resp, dict):
            raise RobotBridgeError(f"expected JSON object response, got {type(resp).__name__}")
        return resp

    def ping(self) -> dict[str, Any]:
        return self.send({"cmd": "ping"})

    def move(self, x: int, y: int) -> dict[str, Any]:
        return self.send({"cmd": "move", "x": int(x), "y": int(y)})

    def click(self, x: int, y: int, button: str = "left", hold_ms: int = 30) -> dict[str, Any]:
        return self.send({
            "cmd": "click",
            "x": int(x),
            "y": int(y),
            "button": button,
            "hold_ms": int(hold_ms),
        })

    def key(self, vk: int, hold_ms: int = 30) -> dict[str, Any]:
        return self.send({"cmd": "key", "vk": int(vk), "hold_ms": int(hold_ms)})

    def text(self, value: str, enter: bool = False) -> dict[str, Any]:
        return self.send({"cmd": "text", "value": value, "enter": bool(enter)})

    def trace_dump(self) -> dict[str, Any]:
        return self.send({"cmd": "trace_dump"})

    def query_ui(self) -> dict[str, Any]:
        return self.send({"cmd": "query_ui"})

    def query_atlas_nodes(self, graph_ids: Sequence[int] | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {"cmd": "query_atlas_nodes"}
        if graph_ids is not None:
            payload["graph_ids"] = [int(g) for g in graph_ids]
        return self.send(payload)

    def query_tooltip(self) -> dict[str, Any]:
        return self.send({"cmd": "query_tooltip"})

    def query_atlas_summary(self) -> dict[str, Any]:
        return self.send({"cmd": "query_atlas_summary"})
