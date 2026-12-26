"""Unit tests for tools/robot/trace_slice.py and Extreme Trace robot wiring."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

ROBOT_DIR = Path(__file__).resolve().parents[1]
if str(ROBOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROBOT_DIR))

import trace_slice as ts


def _write_ndjson(path: Path, rows: list[dict | str]) -> None:
    lines = [r if isinstance(r, str) else json.dumps(r) for r in rows]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


class TraceSliceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.qpc_start = 1_000_000_000
        self.qpc_freq = 10_000_000  # 10 MHz -> 10,000 ticks per ms
        self.meta_row = {
            "type": "meta",
            "v": 1,
            "pid": 1234,
            "qpc": self.qpc_start,
            "qpc_start": self.qpc_start,
            "qpc_freq": self.qpc_freq,
            "utc": "2026-12-25T23:59:59.000Z",
            "tz_offset_min": 0,
        }

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _qpc(self, ms: float) -> int:
        return self.qpc_start + int(round(ms * self.qpc_freq / 1000.0))

    def test_qpc_alignment_gateway_and_wgc_timestamps(self) -> None:
        trace_path = self.dir / "lece-trace.ndjson"
        gw_path = self.dir / "live-gateway.log"
        ts_path = self.dir / "wgc_timestamps.txt"

        _write_ndjson(
            trace_path,
            [
                self.meta_row,
                {"type": "frame", "qpc": self._qpc(0), "t_ms": 0.0, "sf": 1, "pf": 1, "dt_ms": 16.7, "dropped": 0},
                {"type": "input", "qpc": self._qpc(500), "t_ms": 500.0, "sf": 30, "pf": 2, "ev": "mouse_move", "x": 10, "y": 20},
                {"type": "input", "qpc": self._qpc(1500), "t_ms": 1500.0, "sf": 90, "pf": 4, "ev": "mouse_down", "x": 812, "y": 440, "btn": "left"},
                {"type": "hook", "qpc": self._qpc(1520), "t_ms": 1520.0, "sf": 91, "pf": 4, "name": "passive.alloc_guard", "status": "refused", "detail": "missing prereq"},
                "{not valid json",
            ],
        )
        # First line uses QPC anchor; second line uses UTC local time across midnight rollover.
        gw_path.write_text(
            "\n".join(
                [
                    f"23:59:59.999 [move-trace] qpc={self._qpc(1510)} recv C2S opcode=0x018e len=12",
                    "00:00:01.250 player entered town",
                    "00:00:02.000 [packets] S2C opcode=0x0042 len=8",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        # 3-column WGC timestamps: <UTC_ISO_MS> <elapsed_ms> <qpc>
        ts_path.write_text(
            "\n".join(
                [
                    f"2026-12-25T23:59:59.000Z 0.000 {self._qpc(0)}",
                    f"2026-12-26T00:00:00.000Z 1000.000 {self._qpc(1000)}",
                    f"2026-12-26T00:00:00.500Z 1500.000 {self._qpc(1500)}",
                    f"2026-12-26T00:00:01.250Z 2250.000 {self._qpc(2250)}",
                ]
            )
            + "\n",
            encoding="utf-8",
        )

        meta, events, bad_lines, max_dropped = ts.load_trace(trace_path)
        self.assertEqual(bad_lines, 1)
        self.assertEqual(max_dropped, 0)
        events.extend(ts.load_gateway_log(gw_path, meta))
        events.sort(key=lambda e: e.t_ms)
        frames = ts.load_wgc_timestamps(ts_path, meta)
        ts.assign_video_frames(events, frames)

        # Check exact midnight rollover alignment for 00:00:01.250 -> 2250 ms -> frame 3.
        town = next(e for e in events if "entered town" in e.detail)
        self.assertAlmostEqual(town.t_ms, 2250.0, places=2)
        self.assertEqual(town.align_mode, "utc")
        self.assertEqual(town.video_frame, 3)

        # Check QPC-aligned gateway packet at 1510 ms -> nearest frame 2 (1500 ms).
        pkt = next(e for e in events if "0x018e" in e.detail)
        self.assertAlmostEqual(pkt.t_ms, 1510.0, places=2)
        self.assertEqual(pkt.align_mode, "qpc")
        self.assertTrue(pkt.is_packet)
        self.assertEqual(pkt.video_frame, 2)

        # Check click at 1500 ms -> frame 2.
        click = next(e for e in events if e.is_click)
        self.assertEqual(click.video_frame, 2)

    def test_legacy_two_column_wgc_timestamps_utc_fallback(self) -> None:
        trace_path = self.dir / "trace.ndjson"
        ts_path = self.dir / "legacy_ts.txt"
        _write_ndjson(
            trace_path,
            [
                self.meta_row,
                {"type": "input", "qpc": self._qpc(1000), "ev": "mouse_down", "btn": "left", "x": 5, "y": 5},
            ],
        )
        ts_path.write_text(
            "\n".join(
                [
                    "2026-12-25T23:59:59.000Z 0.000",
                    "2026-12-26T00:00:00.000Z 1000.000",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        meta, events, _, _ = ts.load_trace(trace_path)
        frames = ts.load_wgc_timestamps(ts_path, meta)
        self.assertIsNone(frames[0].qpc)
        ts.assign_video_frames(events, frames)
        self.assertEqual(events[0].video_frame, 1)

    def test_slicing_and_category_filters(self) -> None:
        trace_path = self.dir / "trace.ndjson"
        gw_path = self.dir / "gw.log"
        _write_ndjson(
            trace_path,
            [
                self.meta_row,
                {"type": "input", "qpc": self._qpc(200), "ev": "mouse_down", "btn": "left", "x": 1, "y": 2},
                {"type": "input", "qpc": self._qpc(1000), "ev": "mouse_move", "x": 3, "y": 4},
                {"type": "input", "qpc": self._qpc(1500), "ev": "mouse_down", "btn": "left", "x": 5, "y": 6},
                {"type": "hook", "qpc": self._qpc(1550), "name": "h1", "status": "ok"},
                {"type": "hook", "qpc": self._qpc(4000), "name": "h2", "status": "ok"},
            ],
        )
        gw_path.write_text(f"00:00:00.510 [move-trace] qpc={self._qpc(1510)} C2S opcode=0x01\n", encoding="utf-8")

        meta, events, _, _ = ts.load_trace(trace_path)
        events.extend(ts.load_gateway_log(gw_path, meta))
        events.sort(key=lambda e: e.t_ms)

        sliced = ts.filter_events(events, around_sec=1.5, window_sec=0.5)
        self.assertEqual(len(sliced), 3)  # click@1500, pkt@1510, hook@1550

        self.assertEqual(len(ts.filter_events(sliced, clicks=True)), 1)
        self.assertEqual(len(ts.filter_events(sliced, hooks=True)), 1)
        self.assertEqual(len(ts.filter_events(sliced, packets=True)), 1)
        self.assertEqual(len(ts.filter_events(sliced, clicks=True, hooks=True)), 2)

    def test_cli_out_summary_and_missing_optional_files(self) -> None:
        trace_path = self.dir / "trace.ndjson"
        out_path = self.dir / "slice.txt"
        _write_ndjson(
            trace_path,
            [
                self.meta_row,
                {"type": "frame", "qpc": self._qpc(0), "sf": 1, "pf": 1, "dt_ms": 16.0, "dropped": 2},
                {"type": "input", "qpc": self._qpc(100), "ev": "mouse_down", "btn": "left", "x": 100, "y": 200},
                {"type": "hook", "qpc": self._qpc(120), "name": "overlay.read", "status": "ok"},
            ],
        )
        rc = ts.main(
            [
                "--trace", str(trace_path),
                "--gateway", str(self.dir / "does-not-exist.log"),
                "--timestamps", str(self.dir / "missing-ts.txt"),
                "--summary",
                "--out", str(out_path),
            ]
        )
        self.assertEqual(rc, 0)
        text = out_path.read_text(encoding="utf-8")
        self.assertIn("=== Extreme Trace Summary ===", text)
        self.assertIn("dropped_events: 2", text)
        self.assertIn("f=-", text)
        self.assertIn("overlay.read", text)
        self.assertIn("mouse_down", text)


if __name__ == "__main__":
    unittest.main()
