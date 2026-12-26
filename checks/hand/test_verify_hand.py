"""Unit tests for verify-hand.py using temporary directories only."""
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parent / "verify-hand.py"
SPEC = importlib.util.spec_from_file_location("verify_hand", MODULE_PATH)
assert SPEC and SPEC.loader
verify_hand = importlib.util.module_from_spec(SPEC)
sys.modules["verify_hand"] = verify_hand
SPEC.loader.exec_module(verify_hand)


class VerifyHandTests(unittest.TestCase):
    def _make_fixture(self, tmp: Path) -> tuple[Path, Path, Path, Path, dict]:
        base = tmp / "ws"
        client = tmp / "client"
        wt = base / "server_wt"
        src = base / "src"
        state = tmp / "state"
        for d in (client / "Mods/existing", wt / "data", src / "host_dir", src / "mod_dir"):
            d.mkdir(parents=True, exist_ok=True)

        (client / "version.dll").write_bytes(b"orig-version-dll")
        (client / "LocalExile.ClientHost.dll").write_bytes(b"orig-shim")
        (client / "version.txt").write_text("1.6.11\n", encoding="utf-8")
        (client / "Mods/existing/keep.txt").write_text("keep-me", encoding="utf-8")

        (wt / "data/characters.db").write_bytes(b"orig-chars-db")
        (wt / "data/client.db").write_bytes(b"orig-client-db")
        (wt / "data/client.db-wal").write_bytes(b"orig-wal")

        (src / "version.dll").write_bytes(b"new-version-dll")
        (src / "shim.dll").write_bytes(
            b"new-shim-dll " + b" ".join(verify_hand.TRACE_REQUIRED_MARKERS)
        )
        (src / "host_dir/host.dll").write_bytes(b"new-host-dll")
        (src / "new_client.db").write_bytes(b"new-client-db")
        (src / "overlay").mkdir()
        (src / "overlay/dummy.datc64").write_bytes(b"dummy")

        manifest = {
            "name": "test-manifest",
            "server_worktree": str(wt),
            "client_dir": str(client),
            "state_dir": str(state),
            "port_base": 0,
            "patch_port_auto": True,
            "version_txt": "1.9.0-test",
            "overlay_dir": str(src / "overlay"),
            "client_files": [
                {"src": str(src / "version.dll"), "dst_rel": "version.dll"},
                {"src": str(src / "shim.dll"), "dst_rel": "LocalExile.ClientHost.dll"},
                {"src": str(src / "host_dir"), "dst_rel": "nativemods-host"},
            ],
            "server_files": [
                {"src": str(src / "new_client.db"), "dst_rel": "data/client.db"},
            ],
            "server_mods": [],
            "trace_shadowplay": {
                "enabled": True,
                "ring_sec": 30,
                "dump_vk": "0x78",
            },
        }
        return base, client, wt, state, manifest

    def test_parse_excluded_port_ranges_and_pick_free(self) -> None:
        sample = (
            "Protocol tcp Port Exclusion Ranges\n\n"
            "Start Port    End Port\n"
            "----------    --------\n"
            "     22001       22003\n"
            "     22005       22005     *\n"
        )
        ranges = verify_hand.parse_excluded_port_ranges(sample)
        self.assertEqual(ranges, [(22001, 22003), (22005, 22005)])

        busy = {22004}
        picked = verify_hand.pick_free_patch_port(
            start=22001,
            limit=22010,
            excluded=ranges,
            bind_check=lambda p: p not in busy,
        )
        self.assertEqual(picked, 22006)

    def test_build_launch_env_stock_port_base_and_trace(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base, _c, _w, _s, manifest = self._make_fixture(Path(td))
            env = verify_hand.build_launch_env(
                manifest,
                patch_port=22007,
                base_dir=base,
                base_env={"Game_PORT_BASE": "999", "KEEP": "1"},
            )
            self.assertNotIn("Game_PORT_BASE", env)
            self.assertEqual(env["KEEP"], "1")
            self.assertEqual(env["Game_PATCH_URL"], "http://127.0.0.1:22007/")
            self.assertEqual(env["Game_PATCH_WEB_ROOT"], "http://127.0.0.1:22007/")
            self.assertEqual(env["LECE_TRACE"], "1")
            self.assertEqual(env["LECE_TRACE_RING_SEC"], "30")
            self.assertEqual(env["LECE_TRACE_DUMP_VK"], "0x78")
            self.assertEqual(env["LECE_OVERLAY_DIR"], manifest["overlay_dir"])
            self.assertEqual(env["NATIVEMODS_OVERLAY_DIR"], manifest["overlay_dir"])

    def test_build_launch_env_trace_flag_overrides_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base, _c, _w, _s, manifest = self._make_fixture(Path(td))
            manifest["trace_shadowplay"] = {"enabled": False, "ring_sec": 45, "dump_vk": "0x79"}
            env_off = verify_hand.build_launch_env(manifest, patch_port=22001, base_dir=base, base_env={})
            self.assertNotIn("LECE_TRACE", env_off)
            env_on = verify_hand.build_launch_env(
                manifest, patch_port=22001, force_trace=True, base_dir=base, base_env={}
            )
            self.assertEqual(env_on["LECE_TRACE"], "1")
            self.assertEqual(env_on["LECE_TRACE_RING_SEC"], "45")
            self.assertEqual(env_on["LECE_TRACE_DUMP_VK"], "0x79")

    def test_validate_manifest_unpinned_allows_recompile_pinned_enforces(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base, _c, _w, _s, manifest = self._make_fixture(Path(td))
            entries = verify_hand.validate_manifest(manifest, base_dir=base)
            self.assertEqual(len(entries), 4)
            self.assertFalse(any(e["pinned"] for e in entries))

            # Simulate recompile without pin: still valid.
            vsrc = Path(manifest["client_files"][0]["src"])
            vsrc.write_bytes(b"recompiled-version-dll")
            entries2 = verify_hand.validate_manifest(manifest, base_dir=base)
            self.assertNotEqual(entries[0]["sha256"], entries2[0]["sha256"])

            # Pin a wrong hash: must fail.
            manifest["client_files"][0]["expected_sha256"] = "0" * 64
            with self.assertRaisesRegex(RuntimeError, "SHA-256 mismatch"):
                verify_hand.validate_manifest(manifest, base_dir=base)

    def test_stage_and_restore_roundtrip_verifies_sha256_and_cleans_new(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base, client, wt, state, manifest = self._make_fixture(Path(td))
            orig_hashes = {
                "version.dll": verify_hand.sha256_file(client / "version.dll"),
                "shim": verify_hand.sha256_file(client / "LocalExile.ClientHost.dll"),
                "version.txt": verify_hand.sha256_file(client / "version.txt"),
                "chars": verify_hand.sha256_file(wt / "data/characters.db"),
                "client_db": verify_hand.sha256_file(wt / "data/client.db"),
                "wal": verify_hand.sha256_file(wt / "data/client.db-wal"),
            }

            verify_hand.stage_hand_check(manifest, state, base_dir=base, manage_junctions=False)

            self.assertEqual((client / "version.dll").read_bytes(), b"new-version-dll")
            self.assertEqual((client / "nativemods-host/host.dll").read_bytes(), b"new-host-dll")
            self.assertEqual((client / "version.txt").read_text(encoding="utf-8"), "1.9.0-test\n")
            self.assertEqual((wt / "data/client.db").read_bytes(), b"new-client-db")
            self.assertFalse((wt / "data/client.db-wal").exists())

            # Mutate characters.db and create an extra sidecar to verify restore + cleanup.
            (wt / "data/characters.db").write_bytes(b"mutated-chars-db")
            (wt / "data/characters.db-shm").write_bytes(b"extra-shm")

            stats = verify_hand.restore_hand_check(state, base_dir=base)
            self.assertGreaterEqual(stats["verified"], 6)
            self.assertGreaterEqual(stats["removed"], 2)

            self.assertEqual(verify_hand.sha256_file(client / "version.dll"), orig_hashes["version.dll"])
            self.assertEqual(verify_hand.sha256_file(client / "LocalExile.ClientHost.dll"), orig_hashes["shim"])
            self.assertEqual(verify_hand.sha256_file(client / "version.txt"), orig_hashes["version.txt"])
            self.assertEqual(verify_hand.sha256_file(wt / "data/characters.db"), orig_hashes["chars"])
            self.assertEqual(verify_hand.sha256_file(wt / "data/client.db"), orig_hashes["client_db"])
            self.assertEqual(verify_hand.sha256_file(wt / "data/client.db-wal"), orig_hashes["wal"])
            self.assertFalse((client / "nativemods-host").exists())
            self.assertFalse((wt / "data/characters.db-shm").exists())
            self.assertEqual((client / "Mods/existing/keep.txt").read_text(encoding="utf-8"), "keep-me")

    def test_load_manifest_example_defaults(self) -> None:
        mpath = Path(__file__).resolve().parent / "manifests/example.json"
        m = verify_hand.load_manifest(mpath)
        self.assertEqual(m["name"], "example-hand-check")
        self.assertEqual(m["port_base"], 0)
        self.assertTrue(m["patch_port_auto"])
        self.assertTrue(m["trace_shadowplay"]["enabled"])
        self.assertEqual(m["trace_shadowplay"]["ring_sec"], 30)
        self.assertEqual(m["trace_shadowplay"]["dump_vk"], "0x78")

    def test_validate_manifest_requires_trace_config_and_markers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base, _c, _w, _s, manifest = self._make_fixture(Path(td))
            entries = verify_hand.validate_manifest(manifest, base_dir=base)
            self.assertEqual(len(entries), 4)

            shim_src = Path(manifest["client_files"][1]["src"])
            shim_src.write_bytes(b"dummy-shim-without-trace")
            with self.assertRaisesRegex(RuntimeError, "Missing F9 ShadowPlay Extreme Trace markers"):
                verify_hand.validate_manifest(manifest, base_dir=base)
            verify_hand.validate_manifest(manifest, base_dir=base, require_trace=False)

            shim_src.write_bytes(b"ok " + b" ".join(verify_hand.TRACE_REQUIRED_MARKERS))
            manifest["trace_shadowplay"] = {"enabled": False}
            with self.assertRaisesRegex(RuntimeError, "trace_shadowplay.enabled must be true"):
                verify_hand.validate_manifest(manifest, base_dir=base)
            verify_hand.validate_manifest(manifest, base_dir=base, require_trace=False)

    def test_load_manifest_missing_required_field(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bad.json"
            p.write_text(json.dumps({"name": "only-name"}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "server_worktree"):
                verify_hand.load_manifest(p)

    def test_validate_json_report_pass_and_failures(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ok_path = root / "ok.json"
            ok_path.write_text(
                json.dumps({"status": "PASS", "passed": 4, "failed": 0, "skipped": 0}),
                encoding="utf-8",
            )
            data = verify_hand.validate_json_report(ok_path, "matrix")
            self.assertEqual(data["passed"], 4)

            fail_path = root / "fail.json"
            fail_path.write_text(
                json.dumps({"status": "FAIL", "passed": 3, "failed": 1, "skipped": 0}),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(RuntimeError, "did not pass"):
                verify_hand.validate_json_report(fail_path, "matrix")

            bad_status = root / "bad_status.json"
            bad_status.write_text(
                json.dumps({"status": "PASS", "passed": 3, "failed": 2}),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(RuntimeError, "did not pass"):
                verify_hand.validate_json_report(bad_status, "catalog")

            with self.assertRaisesRegex(RuntimeError, "Missing matrix report"):
                verify_hand.validate_json_report(root / "missing.json", "matrix")

    def test_precheck_cli_validates_optional_reports(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _base, _client, _wt, _state, manifest = self._make_fixture(root)
            manifest_path = root / "manifest.json"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            matrix_ok = root / "matrix_ok.json"
            matrix_ok.write_text(
                json.dumps({"status": "PASS", "passed": 2, "failed": 0, "skipped": 0}),
                encoding="utf-8",
            )
            catalog_fail = root / "catalog_fail.json"
            catalog_fail.write_text(
                json.dumps({"status": "FAIL", "passed": 10, "failed": 1, "skipped": 0}),
                encoding="utf-8",
            )

            rc_ok = verify_hand.main([
                str(manifest_path),
                "--precheck",
                "--matrix-report",
                str(matrix_ok),
            ])
            self.assertEqual(rc_ok, 0)

            rc_fail = verify_hand.main([
                str(manifest_path),
                "--precheck",
                "--matrix-report",
                str(matrix_ok),
                "--catalog-report",
                str(catalog_fail),
            ])
            self.assertEqual(rc_fail, 1)


if __name__ == "__main__":
    unittest.main()
