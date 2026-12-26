#!/usr/bin/env python3
"""Stdlib-only PE verifier for PoE 3.29.3d symbol & vtable ledgers."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import struct
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class PESection:
    name: str
    virtual_size: int
    virtual_address: int
    raw_size: int
    raw_pointer: int


class PEFile:
    """Minimal read-only PE32/PE32+ parser using Python stdlib only."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._fp = self.path.open("rb")
        self._file_size = self.path.stat().st_size
        self.image_base = 0
        self.size_of_image = 0
        self.is_pe32_plus = False
        self.pointer_size = 8
        self.machine = 0
        self.sections: list[PESection] = []
        self._parse_headers()

    def close(self) -> None:
        self._fp.close()

    def __enter__(self) -> PEFile:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _read_at(self, offset: int, size: int) -> bytes:
        if offset < 0 or size < 0 or offset + size > self._file_size:
            raise ValueError(
                f"read out of bounds: offset=0x{offset:x} size=0x{size:x} "
                f"file_size=0x{self._file_size:x}"
            )
        self._fp.seek(offset)
        data = self._fp.read(size)
        if len(data) != size:
            raise ValueError(f"short read at 0x{offset:x}: got {len(data)} of {size} bytes")
        return data

    def _parse_headers(self) -> None:
        dos = self._read_at(0, 64)
        if dos[:2] != b"MZ":
            raise ValueError("invalid DOS signature (expected MZ)")
        e_lfanew = struct.unpack_from("<I", dos, 0x3C)[0]

        nt_sig_and_coff = self._read_at(e_lfanew, 24)
        if nt_sig_and_coff[:4] != b"PE\x00\x00":
            raise ValueError("invalid PE signature (expected PE\\0\\0)")
        self.machine, num_sections, _, _, _, opt_size, _ = struct.unpack_from(
            "<HHIIIHH", nt_sig_and_coff, 4
        )
        opt_off = e_lfanew + 24
        if opt_size < 2:
            raise ValueError("optional header too small")
        opt_header = self._read_at(opt_off, opt_size)
        magic = struct.unpack_from("<H", opt_header, 0)[0]
        if magic == 0x20B:
            if opt_size < 60:
                raise ValueError("PE32+ optional header truncated")
            self.is_pe32_plus = True
            self.pointer_size = 8
            self.image_base = struct.unpack_from("<Q", opt_header, 24)[0]
            self.size_of_image = struct.unpack_from("<I", opt_header, 56)[0]
        elif magic == 0x10B:
            if opt_size < 60:
                raise ValueError("PE32 optional header truncated")
            self.is_pe32_plus = False
            self.pointer_size = 4
            self.image_base = struct.unpack_from("<I", opt_header, 28)[0]
            self.size_of_image = struct.unpack_from("<I", opt_header, 56)[0]
        else:
            raise ValueError(f"unsupported PE optional header magic: 0x{magic:x}")

        sec_off = opt_off + opt_size
        sec_table = self._read_at(sec_off, num_sections * 40)
        for i in range(num_sections):
            base = i * 40
            raw_name = sec_table[base : base + 8].split(b"\x00", 1)[0]
            name = raw_name.decode("ascii", errors="replace")
            vsize, vaddr, rsize, rptr = struct.unpack_from("<IIII", sec_table, base + 8)
            self.sections.append(PESection(name, vsize, vaddr, rsize, rptr))

    def rva_to_offset(self, rva: int) -> int | None:
        if rva < 0:
            return None
        for sec in self.sections:
            span = max(sec.virtual_size, sec.raw_size)
            if sec.virtual_address <= rva < sec.virtual_address + span:
                delta = rva - sec.virtual_address
                if delta >= sec.raw_size:
                    return None
                return sec.raw_pointer + delta
        return None

    def read_rva(self, rva: int, size: int) -> bytes:
        offset = self.rva_to_offset(rva)
        if offset is None:
            raise ValueError(f"RVA 0x{rva:x} does not map to raw file data")
        # Ensure the entire read stays inside the same section's raw data.
        for sec in self.sections:
            if sec.virtual_address <= rva < sec.virtual_address + max(sec.virtual_size, sec.raw_size):
                delta = rva - sec.virtual_address
                if delta + size > sec.raw_size:
                    raise ValueError(
                        f"read at RVA 0x{rva:x} (+0x{size:x}) exceeds section "
                        f"{sec.name} raw size (0x{sec.raw_size:x})"
                    )
                break
        return self._read_at(offset, size)

    def read_pointer_at_rva(self, rva: int) -> int:
        raw = self.read_rva(rva, self.pointer_size)
        fmt = "<Q" if self.pointer_size == 8 else "<I"
        return struct.unpack(fmt, raw)[0]

    def sha256(self) -> str:
        h = hashlib.sha256()
        self._fp.seek(0)
        while chunk := self._fp.read(4 * 1024 * 1024):
            h.update(chunk)
        return h.hexdigest()


def parse_hex_int(value: str | int) -> int:
    if isinstance(value, int):
        return value
    return int(value.strip(), 0)


def normalize_hex_pattern(pattern: str) -> list[int | None]:
    """Parse hex string (optional spaces, '??' wildcard) into byte/None list."""
    cleaned = re.sub(r"\s+", "", pattern)
    if len(cleaned) == 0 or len(cleaned) % 2 != 0:
        raise ValueError(f"invalid hex pattern length: {pattern!r}")
    out: list[int | None] = []
    for i in range(0, len(cleaned), 2):
        pair = cleaned[i : i + 2]
        if pair == "??":
            out.append(None)
        else:
            out.append(int(pair, 16))
    return out


def match_pattern(data: bytes, pattern: list[int | None]) -> bool:
    if len(data) != len(pattern):
        return False
    return all(expected is None or actual == expected for actual, expected in zip(data, pattern))


def verify_ledger(
    ledger: dict[str, Any],
    pe: PEFile,
    *,
    skip_sha256: bool = False,
) -> tuple[list[str], dict[str, int]]:
    errors: list[str] = []
    stats = {
        "functions_checked": 0,
        "functions_passed": 0,
        "vtables_checked": 0,
        "vtable_slots_checked": 0,
        "vtable_slots_passed": 0,
        "data_checked": 0,
        "data_passed": 0,
    }

    binary = ledger.get("binary", {})
    expected_base = parse_hex_int(binary.get("image_base", "0x140000000"))
    if pe.image_base != expected_base:
        errors.append(
            f"binary.image_base mismatch: ledger=0x{expected_base:x}, exe=0x{pe.image_base:x}"
        )

    expected_sha = str(binary.get("sha256", "")).strip().lower()
    if not skip_sha256 and expected_sha:
        actual_sha = pe.sha256()
        if actual_sha != expected_sha:
            errors.append(f"binary.sha256 mismatch: ledger={expected_sha}, exe={actual_sha}")

    for fn in ledger.get("functions", []):
        stats["functions_checked"] += 1
        name = fn.get("name", "<unnamed>")
        try:
            rva = parse_hex_int(fn["rva"])
            prologue_hex = fn["prologue_hex"]
            pattern = normalize_hex_pattern(prologue_hex)
            actual = pe.read_rva(rva, len(pattern))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"function {name} (rva={fn.get('rva')}): {exc}")
            continue
        if not match_pattern(actual, pattern):
            errors.append(
                f"function {name} (rva=0x{rva:08x}) prologue mismatch: "
                f"expected={prologue_hex.lower()}, actual={actual.hex()}"
            )
        else:
            stats["functions_passed"] += 1

    vtables = ledger.get("vtables", {})
    if isinstance(vtables, dict):
        vtable_items = [(k, v) for k, v in vtables.items()]
    else:
        vtable_items = [(v.get("name", "<unnamed>"), v) for v in vtables]

    for vt_name, vt in vtable_items:
        stats["vtables_checked"] += 1
        try:
            vt_rva = parse_hex_int(vt["rva"])
        except Exception as exc:  # noqa: BLE001
            errors.append(f"vtable {vt_name}: invalid rva {vt.get('rva')!r}: {exc}")
            continue
        slots = vt.get("slots", {})
        for slot_off_str, slot in slots.items():
            stats["vtable_slots_checked"] += 1
            slot_name = slot.get("name", "<unnamed>") if isinstance(slot, dict) else "<unnamed>"
            try:
                slot_off = parse_hex_int(slot_off_str.lstrip("+"))
                target_rva = parse_hex_int(slot["target_rva"])
                expected_va = expected_base + target_rva
                actual_va = pe.read_pointer_at_rva(vt_rva + slot_off)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"vtable {vt_name}[{slot_off_str}] ({slot_name}): {exc}")
                continue
            if actual_va != expected_va:
                actual_rva_str = (
                    f"0x{actual_va - expected_base:08x}"
                    if actual_va >= expected_base
                    else f"VA 0x{actual_va:x}"
                )
                errors.append(
                    f"vtable {vt_name}[{slot_off_str}] ({slot_name}) mismatch: "
                    f"expected=0x{expected_va:x} (rva=0x{target_rva:08x}), "
                    f"actual=0x{actual_va:x} ({actual_rva_str})"
                )
            else:
                stats["vtable_slots_passed"] += 1

    for item in ledger.get("data", []):
        stats["data_checked"] += 1
        name = item.get("name", "<unnamed>")
        try:
            rva = parse_hex_int(item["rva"])
        except Exception as exc:  # noqa: BLE001
            errors.append(f"data {name}: invalid rva {item.get('rva')!r}: {exc}")
            continue
        if pe.rva_to_offset(rva) is None and not (0 <= rva < pe.size_of_image):
            errors.append(
                f"data {name} (rva=0x{rva:08x}) out of image bounds (size=0x{pe.size_of_image:x})"
            )
        else:
            stats["data_passed"] += 1

    return errors, stats


def collect_known_rvas(ledger: dict[str, Any]) -> dict[int, str]:
    known: dict[int, str] = {}
    for fn in ledger.get("functions", []):
        rva = parse_hex_int(fn["rva"])
        known.setdefault(rva, f"fn:{fn['name']}")
    vtables = ledger.get("vtables", {})
    vtable_items = vtables.items() if isinstance(vtables, dict) else [(v["name"], v) for v in vtables]
    for vt_name, vt in vtable_items:
        vt_rva = parse_hex_int(vt["rva"])
        known.setdefault(vt_rva, f"vtable:{vt_name}")
        for slot_off, slot in vt.get("slots", {}).items():
            target_rva = parse_hex_int(slot["target_rva"])
            known.setdefault(target_rva, f"vtable_slot:{vt_name}[{slot_off}]:{slot.get('name', '')}")
    for item in ledger.get("data", []):
        rva = parse_hex_int(item["rva"])
        known.setdefault(rva, f"data:{item['name']}")
    return known


_RE_RVA_DECL = re.compile(
    r"\b(?:kRva\w+|kVt\w+)\s*=\s*(0x[0-9a-fA-F]+)(?:ull|ul|u|ll|l)?\b"
)
_RE_ABS_VA = re.compile(r"\b(0x14[0-9a-fA-F]{7})(?:ull|ul|u|ll|l)?\b")
_SOURCE_EXTS = {".cpp", ".hpp", ".cc", ".cxx", ".h", ".c"}


def scan_lece_src(
    ledger: dict[str, Any],
    src_dir: Path,
) -> tuple[list[str], int]:
    """Scan C/C++ source under src_dir for hardcoded RVAs/VAs missing from ledger."""
    image_base = parse_hex_int(ledger.get("binary", {}).get("image_base", "0x140000000"))
    known = collect_known_rvas(ledger)
    findings: list[str] = []
    scanned = 0

    for path in sorted(src_dir.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in _SOURCE_EXTS:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for line_no, line in enumerate(text.splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("//"):
                continue
            for m in _RE_RVA_DECL.finditer(line):
                rva = int(m.group(1), 16)
                scanned += 1
                if rva not in known:
                    rel = path.relative_to(src_dir)
                    findings.append(f"{rel}:{line_no}: unknown RVA 0x{rva:08x} ({m.group(0).strip()})")
            for m in _RE_ABS_VA.finditer(line):
                va = int(m.group(1), 16)
                if va == image_base:
                    continue
                rva = va - image_base
                scanned += 1
                if rva not in known:
                    rel = path.relative_to(src_dir)
                    findings.append(f"{rel}:{line_no}: unknown VA 0x{va:x} (rva=0x{rva:08x})")

    return findings, scanned


def main(argv: list[str] | None = None) -> int:
    default_ledger = Path(__file__).with_name("poe_3293d_symbols.json")
    parser = argparse.ArgumentParser(
        description="Verify PoE 3.29.3d symbol & vtable ledger against stock PathOfExileSteam.exe"
    )
    parser.add_argument(
        "--ledger",
        type=Path,
        default=default_ledger,
        help=f"Path to symbol ledger JSON (default: {default_ledger})",
    )
    parser.add_argument(
        "--exe",
        type=Path,
        required=True,
        help="Path to stock PathOfExileSteam.exe (read-only)",
    )
    parser.add_argument(
        "--skip-sha256",
        action="store_true",
        help="Skip full-file SHA-256 verification",
    )
    parser.add_argument(
        "--lece-src",
        type=Path,
        default=None,
        help="Optional LECE source directory to scan for hardcoded RVAs/VAs missing from ledger",
    )
    args = parser.parse_args(argv)

    ledger = json.loads(args.ledger.read_text(encoding="utf-8"))
    with PEFile(args.exe) as pe:
        errors, stats = verify_ledger(ledger, pe, skip_sha256=args.skip_sha256)

    print(
        f"Verified {args.ledger.name} against {args.exe.name}: "
        f"functions {stats['functions_passed']}/{stats['functions_checked']}, "
        f"vtables {stats['vtables_checked']} "
        f"(slots {stats['vtable_slots_passed']}/{stats['vtable_slots_checked']}), "
        f"data {stats['data_passed']}/{stats['data_checked']}"
    )

    scan_findings: list[str] = []
    if args.lece_src is not None:
        scan_findings, scanned = scan_lece_src(ledger, args.lece_src)
        print(
            f"Scanned {args.lece_src}: {scanned} RVA/VA references, "
            f"{len(scan_findings)} not in ledger"
        )
        for item in scan_findings:
            print(f"  WARN: {item}")

    if errors:
        print(f"FAIL ({len(errors)} error(s)):")
        for err in errors:
            print(f"  ERROR: {err}")
        return 1

    print("PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
