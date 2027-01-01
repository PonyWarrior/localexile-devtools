#!/usr/bin/env python3
"""Offline unit tests and optional live GitHub /markdown test for gh_markdown_check.py."""
from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from gh_markdown_check import check_markdown, find_accidental_issue_links, validate_local

HERE = Path(__file__).resolve().parent


def _link(num: int, hovercard: str = "pull_request", cls: str = "issue-link js-issue-link", label: str | None = None) -> str:
    text = f"#{num}" if label is None else label
    return (
        f'<a class="{cls}" data-hovercard-type="{hovercard}" '
        f'href="https://github.com/LocalExile/LocalExile/pull/{num}">{text}</a>'
    )


class LocalChecksTest(unittest.TestCase):
    def test_valid_markdown_passes(self) -> None:
        self.assertEqual(validate_local("Clean `code` and ``a`b``.\n\n```\n`unclosed inside fence\n```\n"), [])

    def test_rejects_bom(self) -> None:
        errs = validate_local("\ufeffhello")
        self.assertTrue(any("BOM" in e for e in errs), errs)

    def test_rejects_empty_and_whitespace(self) -> None:
        self.assertTrue(validate_local(""))
        self.assertTrue(validate_local("   \n\t  "))

    def test_rejects_unclosed_fence(self) -> None:
        errs = validate_local("```text\nhello")
        self.assertTrue(any("fence" in e for e in errs), errs)

    def test_rejects_unclosed_inline_backtick(self) -> None:
        errs = validate_local("missing `close")
        self.assertTrue(any("backtick" in e for e in errs), errs)

    def test_skip_api_skips_network(self) -> None:
        html_out = check_markdown("Optional #1", "LocalExile/LocalExile", skip_api=True)
        self.assertEqual(html_out, "")


class RenderedHtmlChecksTest(unittest.TestCase):
    def test_rejects_forbidden_prefix_words(self) -> None:
        for word in ["Optional", "item", "finding", "point", "bug", "round", "step", "check", "test", "case"]:
            html = f"<p>{word} {_link(42)}</p>"
            errs = find_accidental_issue_links(html)
            self.assertEqual(len(errs), 1, f"expected rejection for {word!r}: {errs}")
            self.assertIn("#42", errs[0])

    def test_rejects_bold_forbidden_prefix(self) -> None:
        html = f"<p><strong>Optional</strong> {_link(1)}</p>"
        errs = find_accidental_issue_links(html)
        self.assertEqual(len(errs), 1, errs)

    def test_rejects_bare_low_numbers(self) -> None:
        for num in (1, 2, 10, 20):
            html = f"<p>See ({_link(num)})</p>"
            errs = find_accidental_issue_links(html)
            self.assertEqual(len(errs), 1, f"expected rejection for #{num}: {errs}")

    def test_allows_explicit_pr_issue_and_high_numbers(self) -> None:
        html = (
            f"<p>PR {_link(8)} and issue {_link(1)} and Core {_link(2845)} "
            f"and {_link(21)} and LocalExile/devtools{_link(8, label='LocalExile/devtools#8')} "
            f"and devtools#8 and Optional item 1 and <code>#1</code></p>"
        )
        self.assertEqual(find_accidental_issue_links(html), [])

    def test_allow_issue_links_override(self) -> None:
        html = f"<p>Optional {_link(1)} and {_link(2)}</p>"
        errs = find_accidental_issue_links(html, allow_issue_links={1})
        self.assertEqual(len(errs), 1, errs)
        self.assertIn("#2", errs[0])

    def test_catches_hovercard_without_issue_link_class(self) -> None:
        html = f"<p>item {_link(3, hovercard='issue', cls='plain')}</p>"
        errs = find_accidental_issue_links(html)
        self.assertEqual(len(errs), 1, errs)

    def test_prefix_does_not_bleed_across_paragraphs(self) -> None:
        html = f"<p>Optional</p>\n<p>Core {_link(2845)}</p>"
        self.assertEqual(find_accidental_issue_links(html), [])


class CliSmokeTest(unittest.TestCase):
    def test_gh_comment_preview_and_bom(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ok_file = Path(tmp) / "ok.md"
            ok_file.write_text("Optional item 1 and Core #2845.\n", encoding="utf-8")
            proc = subprocess.run(
                [
                    sys.executable,
                    str(HERE / "gh-comment.py"),
                    "--repo",
                    "LocalExile/LocalExile",
                    "--number",
                    "1",
                    "--body-file",
                    str(ok_file),
                    "--preview-only",
                    "--skip-api",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("OK preview", proc.stdout)

            bom_file = Path(tmp) / "bom.md"
            bom_file.write_bytes("\ufeffOptional item 1.\n".encode("utf-8"))
            proc_bom = subprocess.run(
                [
                    sys.executable,
                    str(HERE / "gh-comment.py"),
                    "--repo",
                    "LocalExile/LocalExile",
                    "--number",
                    "1",
                    "--body-file",
                    str(bom_file),
                    "--preview-only",
                    "--skip-api",
                ],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(proc_bom.returncode, 0)
            self.assertIn("BOM", proc_bom.stderr)


class LiveGitHubMarkdownTest(unittest.TestCase):
    repo = "LocalExile/LocalExile"

    def test_live_catches_optional_hash_1(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            check_markdown("Optional #1 should be caught.", self.repo)
        self.assertIn("#1", str(ctx.exception))

    def test_live_allows_optional_item_1_and_core_2845(self) -> None:
        rendered = check_markdown("Optional item 1 and Core #2845.", self.repo)
        self.assertIn("2845", rendered)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true", help="Also run live GitHub POST /markdown tests")
    args, remaining = ap.parse_known_args()

    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    suite.addTests(loader.loadTestsFromTestCase(LocalChecksTest))
    suite.addTests(loader.loadTestsFromTestCase(RenderedHtmlChecksTest))
    suite.addTests(loader.loadTestsFromTestCase(CliSmokeTest))
    if args.live:
        suite.addTests(loader.loadTestsFromTestCase(LiveGitHubMarkdownTest))

    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
