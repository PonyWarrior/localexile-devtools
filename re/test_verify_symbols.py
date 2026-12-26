#!/usr/bin/env python3
"""Unit tests for tools/re/verify_symbols.py using a synthetic PE32+ fixture."""

from __future__ import annotations

import hashlib
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify_symbols as vs  # noqa: E402

IMAGE_BASE = 0x140000000
TEXT_RVA = 0x1000
TEXT_RAW = 0x200
RDATA_RVA = 0x2000
RDATA_RAW = 0x400
SECTION_SIZE = 0x200
SIZE_OF_IMAGE = 0x3000

FN_PROLOGUE = bytes.fromhex("48895c24185556574154415541564157")
FN_RVA = TEXT_RVA + 0x10
VTABLE_RVA = RDATA_RVA + 0x20
SLOT_OFFSET = 0x10


def build_synthetic_pe32_plus() -> bytes:
    buf = bytearray(RDATA_RAW + SECTION_SIZE)

    # DOS header
    buf[0:2] = b"MZ"
    e_lfanew = 0x80
    struct.pack_into("<I", buf, 0x3C, e_lfanew)

    # PE signature + COFF header
    buf[e_lfanew : e_lfanew + 4] = b"PE\x00\x00"
    opt_size = 0xF0
    struct.pack_into(
        "<HHIIIHH",
        buf,
        e_lfanew + 4,
        0x8664,  # AMD64
        2,       # NumberOfSections
        0,
        0,
        0,
        opt_size,
        0x0022,
    )

    # PE32+ optional header
    opt_off = e_lfanew + 24
    struct.pack_into("<H", buf, opt_off, 0x20B)
    struct.pack_into("<Q", buf, opt_off + 24, IMAGE_BASE)
    struct.pack_into("<I", buf, opt_off + 56, SIZE_OF_IMAGE)

    # Section table: .text and .rdata
    sec_off = opt_off + opt_size
    buf[sec_off : sec_off + 8] = b".text\x00\x00\x00"
    struct.pack_into("<IIII", buf, sec_off + 8, SECTION_SIZE, TEXT_RVA, SECTION_SIZE, TEXT_RAW)

    sec2_off = sec_off + 40
    buf[sec2_off : sec2_off + 8] = b".rdata\x00\x00"
    struct.pack_into("<IIII", buf, sec2_off + 8, SECTION_SIZE, RDATA_RVA, SECTION_SIZE, RDATA_RAW)

    # Function prologue inside .text
    fn_file_off = TEXT_RAW + (FN_RVA - TEXT_RVA)
    buf[fn_file_off : fn_file_off + len(FN_PROLOGUE)] = FN_PROLOGUE

    # Vtable slot pointer inside .rdata pointing to IMAGE_BASE + FN_RVA
    vt_file_off = RDATA_RAW + (VTABLE_RVA - RDATA_RVA)
    struct.pack_into("<Q", buf, vt_file_off + SLOT_OFFSET, IMAGE_BASE + FN_RVA)

    return bytes(buf)


def make_ledger(sha256: str) -> dict:
    return {
        "binary": {
            "version": "3.29.3d-synth",
            "exe": "synth.exe",
            "sha256": sha256,
            "image_base": f"0x{IMAGE_BASE:x}",
        },
        "functions": [
            {
                "name": "DemoFn",
                "rva": f"0x{FN_RVA:08x}",
                "prologue_hex": FN_PROLOGUE.hex(),
                "category": "test",
                "notes": "synthetic function",
                "used_by": ["test.cpp"],
            }
        ],
        "vtables": {
            "DemoVtable": {
                "rva": f"0x{VTABLE_RVA:08x}",
                "notes": "synthetic vtable",
                "used_by": ["test.cpp"],
                "slots": {
                    f"+0x{SLOT_OFFSET:x}": {
                        "name": "DemoFn",
                        "target_rva": f"0x{FN_RVA:08x}",
                    }
                },
            }
        },
        "data": [
            {
                "name": "DemoData",
                "rva": f"0x{RDATA_RVA:08x}",
                "category": "data",
                "notes": "synthetic data",
                "used_by": ["test.cpp"],
            }
        ],
    }


class VerifySymbolsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.pe_bytes = build_synthetic_pe32_plus()
        self.pe_sha = hashlib.sha256(self.pe_bytes).hexdigest()
        self.exe_path = self.tmp_dir / "synth.exe"
        self.exe_path.write_bytes(self.pe_bytes)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_valid_ledger_passes(self) -> None:
        ledger = make_ledger(self.pe_sha)
        with vs.PEFile(self.exe_path) as pe:
            self.assertTrue(pe.is_pe32_plus)
            self.assertEqual(pe.image_base, IMAGE_BASE)
            self.assertEqual(pe.rva_to_offset(FN_RVA), TEXT_RAW + 0x10)
            self.assertIsNone(pe.rva_to_offset(0x9000))
            errors, stats = vs.verify_ledger(ledger, pe)
        self.assertEqual(errors, [])
        self.assertEqual(stats["functions_passed"], 1)
        self.assertEqual(stats["vtable_slots_passed"], 1)
        self.assertEqual(stats["data_passed"], 1)

    def test_wildcard_prologue_passes(self) -> None:
        ledger = make_ledger(self.pe_sha)
        ledger["functions"][0]["prologue_hex"] = "48 89 ?? 24 18 55"
        with vs.PEFile(self.exe_path) as pe:
            errors, stats = vs.verify_ledger(ledger, pe)
        self.assertEqual(errors, [])
        self.assertEqual(stats["functions_passed"], 1)

    def test_sha256_mismatch_fails(self) -> None:
        ledger = make_ledger("0" * 64)
        with vs.PEFile(self.exe_path) as pe:
            errors, _ = vs.verify_ledger(ledger, pe)
        self.assertTrue(any("sha256 mismatch" in e for e in errors))

    def test_image_base_mismatch_fails(self) -> None:
        ledger = make_ledger(self.pe_sha)
        ledger["binary"]["image_base"] = "0x150000000"
        with vs.PEFile(self.exe_path) as pe:
            errors, _ = vs.verify_ledger(ledger, pe)
        self.assertTrue(any("image_base mismatch" in e for e in errors))

    def test_prologue_mismatch_fails(self) -> None:
        ledger = make_ledger(self.pe_sha)
        ledger["functions"][0]["prologue_hex"] = "90" * 16
        with vs.PEFile(self.exe_path) as pe:
            errors, stats = vs.verify_ledger(ledger, pe)
        self.assertEqual(stats["functions_passed"], 0)
        self.assertTrue(any("prologue mismatch" in e for e in errors))

    def test_vtable_slot_mismatch_fails(self) -> None:
        ledger = make_ledger(self.pe_sha)
        ledger["vtables"]["DemoVtable"]["slots"][f"+0x{SLOT_OFFSET:x}"]["target_rva"] = "0x00001099"
        with vs.PEFile(self.exe_path) as pe:
            errors, stats = vs.verify_ledger(ledger, pe)
        self.assertEqual(stats["vtable_slots_passed"], 0)
        self.assertTrue(any("mismatch" in e for e in errors))

    def test_unmapped_rva_fails(self) -> None:
        ledger = make_ledger(self.pe_sha)
        ledger["functions"][0]["rva"] = "0x00009000"
        with vs.PEFile(self.exe_path) as pe:
            errors, _ = vs.verify_ledger(ledger, pe)
        self.assertTrue(any("does not map" in e for e in errors))

    def test_scan_lece_src_flags_unknown_only(self) -> None:
        src_dir = self.tmp_dir / "src"
        src_dir.mkdir()
        (src_dir / "sample.cpp").write_text(
            "\n".join(
                [
                    f"constexpr uint64_t kRvaKnown = 0x{FN_RVA:08x};",
                    "constexpr uint64_t kRvaUnknown = 0x01234567;",
                    "// constexpr uint64_t kRvaCommented = 0x09999999;",
                    f"constexpr uint64_t kKnownVa = 0x{IMAGE_BASE + FN_RVA:x};",
                    "constexpr uint64_t kUnknownVa = 0x142222222;",
                ]
            ),
            encoding="utf-8",
        )
        findings, scanned = vs.scan_lece_src(make_ledger(self.pe_sha), src_dir)
        self.assertEqual(scanned, 4)
        self.assertEqual(len(findings), 2)
        self.assertTrue(any("0x01234567" in f for f in findings))
        self.assertTrue(any("0x142222222" in f for f in findings))

    def test_cli_exit_codes(self) -> None:
        ledger_path = self.tmp_dir / "ledger.json"
        ledger_path.write_text(json.dumps(make_ledger(self.pe_sha)), encoding="utf-8")
        self.assertEqual(vs.main(["--ledger", str(ledger_path), "--exe", str(self.exe_path)]), 0)

        bad_ledger = make_ledger(self.pe_sha)
        bad_ledger["functions"][0]["prologue_hex"] = "cc" * 16
        ledger_path.write_text(json.dumps(bad_ledger), encoding="utf-8")
        self.assertEqual(vs.main(["--ledger", str(ledger_path), "--exe", str(self.exe_path)]), 1)


if __name__ == "__main__":
    unittest.main()
