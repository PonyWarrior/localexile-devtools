"""Unit tests for robot/matrix_runner.py (no live client needed)."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

ROBOT_DIR = Path(__file__).resolve().parents[1]
if str(ROBOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROBOT_DIR))

import matrix_runner as mr


class MatrixRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_expand_matrix_cartesian_product(self) -> None:
        cells = mr.expand_matrix(
            states=("open", "closed"),
            modifiers=("none", "shift"),
            modes=("stock",),
            inputs=("click", "key"),
        )
        self.assertEqual(len(cells), 8)
        self.assertEqual(cells[0].id, "open|none|stock|click")
        self.assertEqual(cells[-1].id, "closed|shift|stock|key")

    def test_runner_pass_and_skip_and_reports(self) -> None:
        cells = [
            mr.MatrixCell(state="unalloc", modifier="none", mode="atlas", input="click"),
            mr.MatrixCell(state="alloc", modifier="shift", mode="atlas", input="click"),
            mr.MatrixCell(state="locked", modifier="none", mode="atlas", input="click", skip_reason="requires boss"),
        ]

        def execute(cell: mr.MatrixCell):
            if cell.state == "alloc":
                raise mr.SkipCell("not unlocked")
            return True, "ok"

        runner = mr.MatrixRunner(cells, execute)
        report = runner.run()
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(report["passed"], 1)
        self.assertEqual(report["failed"], 0)
        self.assertEqual(report["skipped"], 2)
        self.assertEqual(report["total"], 3)

        json_path, md_path = mr.write_reports(report, self.dir / "out")
        loaded = json.loads(json_path.read_text(encoding="utf-8"))
        self.assertEqual(loaded["status"], "PASS")
        self.assertEqual(loaded["passed"], 1)
        self.assertEqual(loaded["skipped"], 2)
        md = md_path.read_text(encoding="utf-8")
        self.assertIn("# Matrix Report: PASS", md)
        self.assertIn("requires boss", md)
        self.assertIn("not unlocked", md)

    def test_runner_fail_on_false_exception_and_log_delta(self) -> None:
        log = self.dir / "live-gateway.log"
        log.write_text("12:00:00 INFO baseline\n", encoding="utf-8")
        cells = [
            mr.MatrixCell(state="a", input="false"),
            mr.MatrixCell(state="b", input="exc"),
            mr.MatrixCell(state="c", input="log_error"),
            mr.MatrixCell(state="d", input="clean"),
        ]

        def execute(cell: mr.MatrixCell):
            if cell.input == "false":
                return False, "mismatch"
            if cell.input == "exc":
                raise RuntimeError("boom")
            if cell.input == "log_error":
                with log.open("a", encoding="utf-8") as fh:
                    fh.write("12:00:01 CRIT crash\n12:00:02 VEH fault\n")
                return True, "appeared ok"
            return True, "ok"

        runner = mr.MatrixRunner(cells, execute, gateway_log=log)
        report = runner.run()
        self.assertEqual(report["status"], "FAIL")
        self.assertEqual(report["passed"], 1)
        self.assertEqual(report["failed"], 3)
        self.assertEqual(report["skipped"], 0)
        by_id = {r["id"]: r for r in report["results"]}
        self.assertEqual(by_id["a|||false"]["detail"], "mismatch")
        self.assertIn("RuntimeError: boom", by_id["b|||exc"]["detail"])
        self.assertEqual(by_id["c|||log_error"]["status"], "FAIL")
        self.assertEqual(by_id["c|||log_error"]["log_delta"], {"CRIT": 1, "VEH": 1})
        self.assertEqual(by_id["d|||clean"]["status"], "PASS")

    def test_cli_spec_without_execute_skips_and_writes_reports(self) -> None:
        spec_path = self.dir / "spec.json"
        spec_path.write_text(
            json.dumps({"states": ["s1"], "modifiers": ["m1"], "modes": ["normal"], "inputs": ["click"]}),
            encoding="utf-8",
        )
        out_dir = self.dir / "cli_out"
        rc = mr.main(["--spec", str(spec_path), "--out", str(out_dir)])
        self.assertEqual(rc, 0)
        loaded = json.loads((out_dir / "matrix_report.json").read_text(encoding="utf-8"))
        self.assertEqual(loaded["status"], "PASS")
        self.assertEqual(loaded["skipped"], 1)


if __name__ == "__main__":
    unittest.main()
