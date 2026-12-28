import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hardening_warn


class HardeningWarnLockBodiesTests(unittest.TestCase):
    def test_single_line_lock_terminates_on_same_line(self) -> None:
        lines = [
            "void M()",
            "{",
            "    lock (gate) count++;",
            "    await SendAsync();",
            "}",
        ]
        spans = hardening_warn.lock_bodies(lines)
        self.assertEqual(spans, [(2, 2)])
        hits = hardening_warn.scan(
            {"Modules/Core/Foo.cs": [(4, lines[3])]},
            lambda _path: lines,
        )
        self.assertEqual([h for h in hits if h.startswith("H8 ")], [])

    def test_block_lock_still_flags_await_inside(self) -> None:
        lines = [
            "void M()",
            "{",
            "    lock (gate)",
            "    {",
            "        await SendAsync();",
            "    }",
            "}",
        ]
        spans = hardening_warn.lock_bodies(lines)
        self.assertEqual(spans, [(2, 5)])
        hits = hardening_warn.scan(
            {"Modules/Core/Foo.cs": [(5, lines[4])]},
            lambda _path: lines,
        )
        self.assertEqual(len([h for h in hits if h.startswith("H8 ")]), 1)


if __name__ == "__main__":
    unittest.main()
