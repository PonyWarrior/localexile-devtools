"""Declarative State x Modifier x Mode x Input matrix runner for LocalExile robot tests.

Usage (CLI):
  python robot/matrix_runner.py --spec matrix.json --out out_dir [--gateway-log path] [--execute mod:func]
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import importlib
import itertools
import json
from pathlib import Path
import re
import sys
import time
from typing import Any, Callable, Sequence

ROBOT_DIR = Path(__file__).resolve().parent
if str(ROBOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROBOT_DIR))

from live_session import scan_gateway_log


class SkipCell(Exception):
    """Raise inside execute_fn to mark a matrix cell as SKIP with a reason."""


@dataclass(frozen=True)
class MatrixCell:
    state: str
    modifier: str = ""
    mode: str = ""
    input: str = ""
    skip_reason: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def id(self) -> str:
        parts = [self.state, self.modifier, self.mode, self.input]
        return "|".join(parts)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "state": self.state,
            "modifier": self.modifier,
            "mode": self.mode,
            "input": self.input,
            "skip_reason": self.skip_reason,
            "metadata": dict(self.metadata),
        }


@dataclass
class MatrixResult:
    cell: MatrixCell
    status: str  # "PASS" | "FAIL" | "SKIP"
    detail: str = ""
    duration_ms: float = 0.0
    log_delta: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.cell.id,
            "cell": self.cell.to_dict(),
            "status": self.status,
            "detail": self.detail,
            "duration_ms": round(self.duration_ms, 2),
            "log_delta": dict(self.log_delta),
        }


def expand_matrix(
    states: Sequence[str],
    modifiers: Sequence[str] = ("",),
    modes: Sequence[str] = ("",),
    inputs: Sequence[str] = ("",),
) -> list[MatrixCell]:
    """Return Cartesian product of (state, modifier, mode, input) cells."""
    return [
        MatrixCell(state=s, modifier=mod, mode=mode, input=inp)
        for s, mod, mode, inp in itertools.product(states, modifiers, modes, inputs)
    ]


def load_cells_from_spec(spec: dict[str, Any]) -> list[MatrixCell]:
    """Build MatrixCell list from either explicit `cells` or Cartesian axes."""
    if "cells" in spec:
        cells: list[MatrixCell] = []
        for raw in spec["cells"]:
            cells.append(
                MatrixCell(
                    state=str(raw["state"]),
                    modifier=str(raw.get("modifier", "")),
                    mode=str(raw.get("mode", "")),
                    input=str(raw.get("input", "")),
                    skip_reason=raw.get("skip_reason"),
                    metadata=dict(raw.get("metadata") or {}),
                )
            )
        return cells
    return expand_matrix(
        states=[str(x) for x in spec.get("states", ())],
        modifiers=[str(x) for x in spec.get("modifiers", ("",))],
        modes=[str(x) for x in spec.get("modes", ("",))],
        inputs=[str(x) for x in spec.get("inputs", ("",))],
    )


def _positive_delta(before: dict[str, int], after: dict[str, int]) -> dict[str, int]:
    delta: dict[str, int] = {}
    for key, val in after.items():
        diff = val - before.get(key, 0)
        if diff > 0:
            delta[key] = diff
    return delta


def format_markdown_report(report: dict[str, Any]) -> str:
    """Render a compact Markdown table for matrix_report.md."""
    lines = [
        f"# Matrix Report: {report['status']}",
        "",
        f"- Passed: {report['passed']}",
        f"- Failed: {report['failed']}",
        f"- Skipped: {report['skipped']}",
        f"- Total: {report['total']}",
        "",
        "| Cell | Status | Duration (ms) | Log Delta | Detail |",
        "| --- | --- | ---: | --- | --- |",
    ]
    for item in report["results"]:
        delta = (
            ", ".join(f"{k}+{v}" for k, v in item["log_delta"].items())
            if item["log_delta"]
            else "-"
        )
        detail = str(item.get("detail") or "").replace("\n", " ").replace("|", "\\|")
        lines.append(
            f"| `{item['id']}` | {item['status']} | {item['duration_ms']:.2f} | {delta} | {detail} |"
        )
    lines.append("")
    return "\n".join(lines)


def write_reports(report: dict[str, Any], out_dir: str | Path) -> tuple[Path, Path]:
    """Write matrix_report.json and matrix_report.md into out_dir."""
    target = Path(out_dir)
    target.mkdir(parents=True, exist_ok=True)
    json_path = target / "matrix_report.json"
    md_path = target / "matrix_report.md"
    json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(format_markdown_report(report), encoding="utf-8")
    return json_path, md_path


class MatrixRunner:
    """Executes MatrixCell entries and records pass/fail/skip and log deltas."""

    def __init__(
        self,
        cells: Sequence[MatrixCell],
        execute_fn: Callable[[MatrixCell], Any],
        *,
        gateway_log: str | Path | None = None,
        ignore_patterns: Sequence[str | re.Pattern[str]] = (),
        fail_on_log_delta: bool = True,
    ) -> None:
        self.cells = list(cells)
        self.execute_fn = execute_fn
        self.gateway_log = Path(gateway_log) if gateway_log is not None else None
        self.ignore_patterns = tuple(ignore_patterns)
        self.fail_on_log_delta = fail_on_log_delta

    def run(self) -> dict[str, Any]:
        results: list[MatrixResult] = []
        passed = 0
        failed = 0
        skipped = 0

        for cell in self.cells:
            if cell.skip_reason is not None:
                results.append(MatrixResult(cell=cell, status="SKIP", detail=cell.skip_reason))
                skipped += 1
                continue

            before = (
                scan_gateway_log(self.gateway_log, self.ignore_patterns)
                if self.gateway_log is not None
                else {}
            )
            start = time.monotonic()
            status = "PASS"
            detail = ""
            try:
                outcome = self.execute_fn(cell)
                if isinstance(outcome, tuple) and len(outcome) == 2:
                    ok, msg = outcome
                    status = "PASS" if ok else "FAIL"
                    detail = str(msg)
                elif isinstance(outcome, bool):
                    status = "PASS" if outcome else "FAIL"
                elif outcome is None:
                    status = "PASS"
                else:
                    detail = str(outcome)
            except SkipCell as exc:
                status = "SKIP"
                detail = str(exc) or "skipped"
            except Exception as exc:
                status = "FAIL"
                detail = f"{type(exc).__name__}: {exc}"
            duration_ms = (time.monotonic() - start) * 1000.0

            delta: dict[str, int] = {}
            if self.gateway_log is not None:
                after = scan_gateway_log(self.gateway_log, self.ignore_patterns)
                delta = _positive_delta(before, after)
                if delta and self.fail_on_log_delta and status == "PASS":
                    status = "FAIL"
                    delta_txt = ", ".join(f"{k}+{v}" for k, v in delta.items())
                    detail = f"{detail}; log delta: {delta_txt}" if detail else f"log delta: {delta_txt}"

            results.append(
                MatrixResult(
                    cell=cell,
                    status=status,
                    detail=detail,
                    duration_ms=duration_ms,
                    log_delta=delta,
                )
            )
            if status == "PASS":
                passed += 1
            elif status == "FAIL":
                failed += 1
            else:
                skipped += 1

        return {
            "status": "PASS" if failed == 0 else "FAIL",
            "passed": passed,
            "failed": failed,
            "skipped": skipped,
            "total": len(results),
            "results": [r.to_dict() for r in results],
        }


def _load_execute_fn(spec: str) -> Callable[[MatrixCell], Any]:
    module_name, sep, attr = spec.partition(":")
    if not sep or not module_name or not attr:
        raise ValueError(f"--execute must be module:func, got {spec!r}")
    module = importlib.import_module(module_name)
    fn = getattr(module, attr)
    if not callable(fn):
        raise TypeError(f"{spec!r} is not callable")
    return fn


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run a declarative State x Modifier x Mode x Input matrix.")
    parser.add_argument("--spec", required=True, help="Path to matrix JSON spec.")
    parser.add_argument("--out", required=True, help="Output directory for matrix_report.{json,md}.")
    parser.add_argument("--gateway-log", help="Optional gateway log path for per-cell error/CRIT/VEH deltas.")
    parser.add_argument("--execute", help="Python callable as module:func receiving MatrixCell.")
    args = parser.parse_args(argv)

    spec_data = json.loads(Path(args.spec).read_text(encoding="utf-8"))
    cells = load_cells_from_spec(spec_data)
    if args.execute:
        exec_fn = _load_execute_fn(args.execute)
    else:
        def exec_fn(_cell: MatrixCell) -> Any:
            raise SkipCell("no --execute handler provided")

    runner = MatrixRunner(cells, exec_fn, gateway_log=args.gateway_log)
    report = runner.run()
    json_path, md_path = write_reports(report, args.out)
    print(
        f"Matrix {report['status']}: passed={report['passed']} failed={report['failed']} "
        f"skipped={report['skipped']} -> {json_path}, {md_path}"
    )
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
