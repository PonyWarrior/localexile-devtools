"""Unit tests for tools/robot/live_session.py (no real clients or locks)."""

from __future__ import annotations

import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import unittest
import wave

ROBOT_DIR = Path(__file__).resolve().parents[1]
if str(ROBOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROBOT_DIR))

import live_session as ls


SAMPLE_NETSH = """
Protocol tcp Port Exclusion Ranges

Start Port    End Port
----------    --------
        80          80
      8078        8177
     20426       20525
     21141       22176
     25200       25219
     50000       50059     *

* - Administered port exclusions.
"""


def _ok(stdout: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=0, stdout=stdout, stderr="")


class PortSelectionTests(unittest.TestCase):
    def test_parse_excluded_port_ranges(self) -> None:
        ranges = ls.parse_excluded_port_ranges(SAMPLE_NETSH)
        self.assertEqual(
            ranges,
            [
                (80, 80),
                (8078, 8177),
                (20426, 20525),
                (21141, 22176),
                (25200, 25219),
                (50000, 50059),
            ],
        )

    def test_find_free_port_base_skips_excluded_and_occupied(self) -> None:
        calls: list[list[str]] = []

        def fake_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            return _ok(SAMPLE_NETSH)

        # 25200 overlaps excluded 25200-25219; 25305 is occupied; 25400-25419 is free.
        port_base = ls.find_free_port_base(
            preferred=25200,
            span=20,
            step=100,
            port_check=lambda p: p != 25305,
            runner=fake_runner,
        )
        self.assertEqual(port_base, 25400)
        self.assertEqual(
            calls[0],
            ["netsh", "interface", "ipv4", "show", "excludedportrange", "protocol=tcp"],
        )

    def test_find_free_port_base_skips_hyperv_ranges(self) -> None:
        excluded = ls.parse_excluded_port_ranges(SAMPLE_NETSH)
        self.assertEqual(
            ls.find_free_port_base(
                preferred=21100,
                span=50,
                step=100,
                excluded_ranges=excluded,
                port_check=lambda _p: True,
            ),
            22200,
        )

    def test_find_free_port_base_exhausted_raises(self) -> None:
        with self.assertRaises(RuntimeError):
            ls.find_free_port_base(
                preferred=65500,
                span=20,
                step=100,
                excluded_ranges=[(65500, 65535)],
                port_check=lambda _p: True,
            )


class LogScanTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_scan_gateway_log_counts_and_ignores(self) -> None:
        log = self.dir / "live-gateway.log"
        log.write_text(
            "\n".join(
                [
                    "12:00:00 INFO server started",
                    "12:00:01 CRIT fatal socket failure",
                    "12:00:02 ERROR benign known noise",
                    "12:00:03 ERROR real failure",
                    "12:00:04 Unhandled exception in tick",
                    "12:00:05 VEH access violation at 0x10",
                    "12:00:06 ERROR ignored regex item",
                    "12:00:07 CRITICAL should not match word boundary",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        counts = ls.scan_gateway_log(
            log,
            ignore_patterns=["benign known", re.compile(r"ignored regex")],
        )
        self.assertEqual(counts, {"CRIT": 1, "ERROR": 1, "Unhandled": 1, "VEH": 1})

    def test_scan_gateway_log_missing_file(self) -> None:
        self.assertEqual(
            ls.scan_gateway_log(self.dir / "nope.log"),
            {"CRIT": 0, "ERROR": 0, "Unhandled": 0, "VEH": 0},
        )


class LiveSessionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.worktree = self.root / "wt"
        (self.worktree / "data").mkdir(parents=True)
        (self.worktree / "Client").mkdir(parents=True)
        (self.worktree / "Mods" / "Binaries").mkdir(parents=True)
        (self.worktree / "scripts" / "dev").mkdir(parents=True)
        (self.worktree / "scripts" / "dev" / "live.ps1").write_text("# stub\n", encoding="utf-8")

        self.db = self.worktree / "data" / "characters.db"
        self.db.write_bytes(b"original-characters-db")
        self.client_db = self.worktree / "data" / "client.db"
        self.client_db.write_bytes(b"original-client-db")
        self.version_dll = self.worktree / "Client" / "version.dll"
        self.version_dll.write_bytes(b"original-version-dll")
        self.host_dll = self.worktree / "Mods" / "Binaries" / "LocalExile.ClientHost.dll"
        self.host_dll.write_bytes(b"original-host-dll")

        self.gm_src = self.root / "gm-commands-src"
        self.gm_src.mkdir()
        (self.gm_src / "gm.dll").write_bytes(b"gm-binary")

        self.run_dir = self.root / "run"
        self.calls: list[list[str]] = []

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _fake_runner(self, cmd: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(cmd)
        if cmd[0] == "netsh":
            return _ok(SAMPLE_NETSH)
        return _ok("ok")

    def test_user_client_guard_allows_agent_copies(self) -> None:
        user_client = r"C:\Games\ExampleClient"
        old = os.environ.get("LOCALEXILE_CLIENT_ROOT")
        os.environ["LOCALEXILE_CLIENT_ROOT"] = user_client
        try:
            self.assertTrue(ls._is_user_client_path(Path(user_client)))
            self.assertTrue(ls._is_user_client_path(Path(user_client) / "Client.exe"))
            self.assertFalse(ls._is_user_client_path(Path(r"C:\Games\ExampleClient A")))
            self.assertFalse(ls._is_user_client_path(Path(r"C:\Games\ExampleClient G\data\x")))
        finally:
            if old is None:
                os.environ.pop("LOCALEXILE_CLIENT_ROOT", None)
            else:
                os.environ["LOCALEXILE_CLIENT_ROOT"] = old

    def test_rejects_user_client_owner_and_path(self) -> None:
        user_client = r"C:\Games\ExampleClient"
        old = os.environ.get("LOCALEXILE_CLIENT_ROOT")
        os.environ["LOCALEXILE_CLIENT_ROOT"] = user_client
        try:
            with self.assertRaises(ValueError):
                with ls.LiveSession(self.worktree, owner="user-check", runner=self._fake_runner):
                    pass
            with self.assertRaises(ValueError):
                with ls.LiveSession(self.worktree, owner="robot-1", client="user", runner=self._fake_runner):
                    pass
            with self.assertRaises(ValueError):
                with ls.LiveSession(user_client, owner="robot-1", runner=self._fake_runner):
                    pass
        finally:
            if old is None:
                os.environ.pop("LOCALEXILE_CLIENT_ROOT", None)
            else:
                os.environ["LOCALEXILE_CLIENT_ROOT"] = old

    def test_full_lifecycle_backup_gm_trace_restore_and_cleanup(self) -> None:
        orig_db_sha = ls.sha256_file(self.db)
        orig_client_db_sha = ls.sha256_file(self.client_db)
        orig_ver_sha = ls.sha256_file(self.version_dll)
        orig_host_sha = ls.sha256_file(self.host_dll)

        # Ensure trace env vars are unset before entering.
        saved_before = {k: os.environ.pop(k, None) for k in ("LECE_TRACE", "ROBOT_TRACE", "LECE_TRACE_OUT")}
        try:
            session = ls.LiveSession(
                self.worktree,
                owner="test-owner",
                client="A",
                port_base=25400,
                gm=True,
                trace=True,
                extra_backups=(
                    "client.db",
                    "version.dll",
                    self.host_dll,
                ),
                run_dir=self.run_dir,
                gm_src=self.gm_src,
                runner=self._fake_runner,
            )
            with session as s:
                self.assertTrue(s.lock_taken)
                self.assertTrue(s.gm_dst.exists())
                self.assertTrue((s.gm_dst / "gm.dll").exists())
                self.assertEqual(os.environ.get("LECE_TRACE"), "1")
                self.assertEqual(os.environ.get("ROBOT_TRACE"), "1")
                self.assertEqual(
                    os.environ.get("LECE_TRACE_OUT"),
                    str(self.run_dir / "lece_trace.ndjson"),
                )
                self.assertEqual(os.environ.get("Game_PORT_BASE"), "25400")

                # Mutate backed-up files and create WAL/SHM sidecars that did not exist.
                self.db.write_bytes(b"mutated-db")
                (self.worktree / "data" / "characters.db-wal").write_bytes(b"wal")
                (self.worktree / "data" / "characters.db-shm").write_bytes(b"shm")
                self.client_db.write_bytes(b"mutated-client-db")
                self.version_dll.write_bytes(b"mutated-version-dll")
                self.host_dll.write_bytes(b"mutated-host-dll")

            self.assertTrue(session.gm_absent)
            self.assertFalse(session.gm_dst.exists())
            self.assertTrue(session.sha_match)
            self.assertEqual(ls.sha256_file(self.db), orig_db_sha)
            self.assertEqual(ls.sha256_file(self.client_db), orig_client_db_sha)
            self.assertEqual(ls.sha256_file(self.version_dll), orig_ver_sha)
            self.assertEqual(ls.sha256_file(self.host_dll), orig_host_sha)
            self.assertFalse((self.worktree / "data" / "characters.db-wal").exists())
            self.assertFalse((self.worktree / "data" / "characters.db-shm").exists())
            self.assertFalse(session.lock_taken)
            self.assertEqual(session.cleanup_errors, [])
            self.assertIsNone(os.environ.get("LECE_TRACE"))
            self.assertIsNone(os.environ.get("ROBOT_TRACE"))
            self.assertIsNone(os.environ.get("LECE_TRACE_OUT"))

            # Verify lock take -> server stop -> lock release command sequence.
            flat = [" ".join(c) for c in self.calls]
            self.assertTrue(any("take -Owner test-owner" in c for c in flat))
            self.assertTrue(any("-Stop -PortBase 25400" in c for c in flat))
            self.assertTrue(any("release -Owner test-owner" in c for c in flat))
        finally:
            for k, v in saved_before.items():
                if v is not None:
                    os.environ[k] = v

    def test_cleanup_runs_on_exception(self) -> None:
        orig_sha = ls.sha256_file(self.db)
        session = ls.LiveSession(
            self.worktree,
            owner="exc-owner",
            port_base=25500,
            gm=True,
            gm_src=self.gm_src,
            runner=self._fake_runner,
        )
        with self.assertRaisesRegex(RuntimeError, "boom"):
            with session:
                self.db.write_bytes(b"corrupted")
                (self.worktree / "data" / "characters.db-wal").write_bytes(b"dirty-wal")
                raise RuntimeError("boom")

        self.assertTrue(session.gm_absent)
        self.assertTrue(session.sha_match)
        self.assertEqual(ls.sha256_file(self.db), orig_sha)
        self.assertFalse((self.worktree / "data" / "characters.db-wal").exists())
        self.assertFalse(session.lock_taken)
        self.assertTrue(any("release" in " ".join(c) for c in self.calls))

    def test_partial_enter_failure_releases_lock(self) -> None:
        session = ls.LiveSession(
            self.worktree,
            owner="partial-owner",
            port_base=25600,
            gm=True,
            gm_src=self.root / "missing-gm-src",
            runner=self._fake_runner,
        )
        with self.assertRaises(FileNotFoundError):
            with session:
                pass

        self.assertFalse(session.lock_taken)
        self.assertTrue(any("release" in " ".join(c) for c in self.calls))

    def test_dry_run_makes_no_changes_or_subprocess_calls(self) -> None:
        session = ls.LiveSession(
            self.worktree,
            owner="dry-owner",
            port_base=25700,
            gm=True,
            trace=True,
            run_dir=self.run_dir,
            gm_src=self.gm_src,
            dry_run=True,
            runner=self._fake_runner,
        )
        with session as s:
            self.assertFalse(s.lock_taken)
            self.assertFalse(s.gm_dst.exists())
        self.assertEqual(self.calls, [])
        self.assertTrue(s.gm_absent)
        self.assertTrue(s.sha_match)
        self.assertIn("lock_take:dry-owner", s.actions)
        self.assertIn("server_stop:25700", s.actions)


class AudioAndAnimationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write_wav(self, path: Path, samples: list[int], sampwidth: int = 2) -> None:
        with wave.open(str(path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(sampwidth)
            wf.setframerate(8000)
            if sampwidth == 2:
                wf.writeframes(struct.pack(f"<{len(samples)}h", *samples))
            elif sampwidth == 1:
                wf.writeframes(bytes(samples))
            else:
                raise ValueError(f"Unsupported width in test: {sampwidth}")

    def test_assert_audio_fired_matches_log_after_offset(self) -> None:
        log = self.dir / "trace.log"
        prefix = "12:00:00 INFO fmod old event before action\n"
        log.write_text(prefix, encoding="utf-8")
        offset = len(prefix.encode("utf-8"))

        # Before new audio line is written, offset skips old line -> must fail.
        with self.assertRaises(AssertionError):
            ls.assert_audio_fired(log, since_offset=offset, timeout_ms=0)

        with log.open("a", encoding="utf-8") as fh:
            fh.write("12:00:01 INFO event:/SFX/PassiveAllocated\n")

        res = ls.assert_audio_fired(
            log,
            since_offset=offset,
            patterns=[r"event:/SFX/PassiveAllocated"],
            timeout_ms=0,
        )
        self.assertTrue(res["matched"])
        self.assertEqual(res["source"], "log")
        self.assertIn("PassiveAllocated", res["line"])

    def test_assert_audio_fired_wav_peak_threshold(self) -> None:
        quiet = self.dir / "quiet.wav"
        loud = self.dir / "loud.wav"
        self._write_wav(quiet, [0, 10, -10, 0])
        self._write_wav(loud, [0, 16384, -8000, 0])

        with self.assertRaises(AssertionError):
            ls.assert_audio_fired(log_path=None, since_offset=0, wav_path=quiet, min_peak=0.05)

        res = ls.assert_audio_fired(log_path=None, since_offset=0, wav_path=loud, min_peak=0.1)
        self.assertTrue(res["matched"])
        self.assertEqual(res["source"], "wav")
        self.assertGreaterEqual(res["peak"], 0.49)

    def test_assert_animation_frames_detects_transient_pulse(self) -> None:
        # Start and end frames are identical (0,0,0,0), middle frame flashes (10,10,10,10).
        frames = [
            bytes([0, 0, 0, 0]),
            bytes([0, 0, 0, 0]),
            bytes([10, 10, 10, 10]),
            bytes([0, 0, 0, 0]),
            bytes([0, 0, 0, 0]),
        ]
        idx = {"i": 0}

        def capture(_rect):
            frame = frames[idx["i"]]
            idx["i"] += 1
            return frame

        sleeps: list[float] = []
        res = ls.assert_animation_frames(
            capture,
            rect=(0, 0, 2, 2),
            duration_ms=400,
            samples=5,
            min_frame_delta=2.0,
            sleep_fn=sleeps.append,
        )
        self.assertEqual(res["samples"], 5)
        self.assertEqual(res["max_delta"], 10.0)
        self.assertEqual(len(sleeps), 4)

    def test_assert_animation_frames_fails_on_static_frames(self) -> None:
        with self.assertRaisesRegex(AssertionError, "No transient animation detected"):
            ls.assert_animation_frames(
                lambda _rect: bytes([5, 5, 5, 5]),
                rect=(0, 0, 2, 2),
                duration_ms=100,
                samples=3,
                min_frame_delta=1.0,
                sleep_fn=lambda _s: None,
            )


if __name__ == "__main__":
    unittest.main()
