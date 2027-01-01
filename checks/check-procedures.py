#!/usr/bin/env python3
"""Procedure size-budget, line-wall, and optional hardlink guard for LocalExile devtools."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BUDGETS: list[tuple[str, int, int]] = [
    # (relative path, max_bytes, max_line_chars)
    ("AGENTS.md", 16_384, 1_400),
    ("review/AGENTS.md", 20_480, 1_400),
    ("review/prompts/_hardening-pass.md", 43_008, 1_400),
    ("review/prompts/_diff-review.md", 10_240, 1_400),
    ("review/prompts/_implementation.md", 10_240, 1_400),
    ("review/prompts/_design-challenge.md", 10_240, 1_400),
]


def check_file(path: Path, max_bytes: int, max_line: int) -> list[str]:
    errs: list[str] = []
    if not path.is_file():
        return [f"MISSING: {path}"]
    raw = path.read_bytes()
    if len(raw) > max_bytes:
        errs.append(f"OVER BUDGET: {path.name} is {len(raw):,} B > {max_bytes:,} B (+{len(raw) - max_bytes:,} B)")
    text = raw.decode("utf-8", errors="replace")
    longest_ln, longest_len = 0, 0
    for idx, line in enumerate(text.splitlines(), 1):
        if len(line) > longest_len:
            longest_ln, longest_len = idx, len(line)
    if longest_len > max_line:
        errs.append(f"LINE WALL: {path.name}:{longest_ln} is {longest_len} chars > {max_line} chars")
    return errs


def check_hardlink(a: Path, b: Path) -> list[str]:
    if not a.is_file() or not b.is_file():
        return [f"HARDLINK MISSING: {a} / {b}"]
    sa, sb = os.stat(a), os.stat(b)
    if sa.st_ino != sb.st_ino or sa.st_nlink < 2:
        return [f"HARDLINK BROKEN: {a} (ino={sa.st_ino}, nlink={sa.st_nlink}) vs {b} (ino={sb.st_ino})"]
    return []


def run_self_test() -> int:
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "sample.md"
        p.write_text("short line\n", encoding="utf-8")
        assert check_file(p, 100, 50) == []
        p.write_text("x" * 200, encoding="utf-8")
        errs = check_file(p, 100, 50)
        assert len(errs) == 2 and "OVER BUDGET" in errs[0] and "LINE WALL" in errs[1], errs
    print("SELF-TEST PASS")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Check procedure markdown size budgets and line lengths.")
    ap.add_argument("--self-test", action="store_true", help="Run built-in self-tests and exit")
    ap.add_argument("--root", type=Path, default=ROOT, help="Repository root containing procedure files")
    ap.add_argument(
        "--hardlink",
        nargs=2,
        metavar=("A", "B"),
        help="Optional pair of paths that must be hardlinked together",
    )
    args = ap.parse_args(argv)

    if args.self_test:
        return run_self_test()

    errors: list[str] = []
    for rel, max_bytes, max_line in DEFAULT_BUDGETS:
        path = args.root / rel
        sz = path.stat().st_size if path.is_file() else 0
        pct = (100.0 * sz / max_bytes) if max_bytes else 0.0
        print(f"{rel:38s} {sz:6,d} / {max_bytes:6,d} B ({pct:5.1f}%)")
        errors.extend(check_file(path, max_bytes, max_line))
    if args.hardlink:
        errors.extend(check_hardlink(Path(args.hardlink[0]), Path(args.hardlink[1])))
    if errors:
        print("\nFAIL:")
        for e in errors:
            print(f"  - {e}")
        return 1
    print("OK: all procedure files within budget and no line walls.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
