#!/usr/bin/env python3
"""Unit tests for preflight.py using real temporary git repositories."""
from __future__ import annotations

import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import preflight


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return res.stdout.strip()


def _init_repo(root: Path) -> tuple[Path, str]:
    repo = root / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "core.autocrlf", "false")
    (repo / "src").mkdir()
    (repo / "src" / "Sample.cs").write_text("class Sample {}\n", encoding="utf-8", newline="\n")
    (repo / "README.md").write_text("# Sample\n", encoding="utf-8", newline="\n")
    (repo / "GameServer.slnx").write_text(
        "<Solution>\n"
        '  <Project Path="src/A.csproj" />\n'
        '  <Project Path="src/B.csproj" />\n'
        '  <Project Path="src/C.csproj" />\n'
        "</Solution>\n",
        encoding="utf-8",
        newline="\n",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "initial")
    base = _git(repo, "rev-parse", "HEAD")
    return repo, base


def _commit(repo: Path, msg: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", msg)
    return _git(repo, "rev-parse", "HEAD")


def _valid_draft(head_sha: str, base_sha: str, extra: str = "", projects_text: str = "3 projects") -> str:
    return (
        "## What changes\n"
        f"Updated Sample.cs ({projects_text}) at {head_sha[:10]}.\n"
        f"Base commit: {base_sha[:10]}\n"
        f"{extra}\n"
        "## Layer\n"
        "Framework (src/)\n\n"
        "## Issue\n"
        "None\n\n"
        "## Checks\n"
        "- [x] unit tests pass\n\n"
        "## For the reviewer\n"
        "Verify Sample.cs changes.\n"
    )


class PreflightTests(unittest.TestCase):
    def test_clean_repo_and_draft_exits_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, base = _init_repo(root)
            (repo / "src" / "Sample.cs").write_text(
                "class Sample\n"
                "{\n"
                "    private readonly object _gate = new();\n"
                "    public void Ok()\n"
                "    {\n"
                "        lock (_gate) { var x = 1; }\n"
                "    }\n"
                "}\n",
                encoding="utf-8",
                newline="\n",
            )
            head = _commit(repo, "feat: clean change")
            draft = root / "draft.md"
            draft.write_text(_valid_draft(head, base), encoding="utf-8", newline="\n")

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = preflight.main([
                    "--repo", str(repo),
                    "--base", base,
                    "--head", head,
                    "--draft", str(draft),
                    "--repo-kind", "core",
                    "--json",
                ])
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["findings"], [])

    def test_git_diff_check_trailing_whitespace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, base = _init_repo(root)
            (repo / "src" / "Sample.cs").write_text("class Sample {}   \n", encoding="utf-8", newline="\n")
            head = _commit(repo, "chore: trailing ws")

            findings = preflight.run_preflight(repo, base, head)
            rules = [f["rule"] for f in findings]
            self.assertIn("GIT-DIFF-CHECK", rules)
            self.assertEqual(preflight.compute_exit_code(findings, warn_only=True), 1)

    def test_core_tests_modified_is_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, base = _init_repo(root)
            (repo / "tests").mkdir()
            (repo / "tests" / "FooTests.cs").write_text("class FooTests {}\n", encoding="utf-8")
            head = _commit(repo, "test: add test")

            core_findings = preflight.run_preflight(repo, base, head, repo_kind="core")
            self.assertTrue(any(f["rule"] == "CORE-TESTS-MODIFIED" for f in core_findings))

            mods_findings = preflight.run_preflight(repo, base, head, repo_kind="mods")
            self.assertFalse(any(f["rule"] == "CORE-TESTS-MODIFIED" for f in mods_findings))

    def test_line_length_ignores_md_tables_and_urls(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, base = _init_repo(root)
            long_cs = " " * 4 + "var x = \"" + ("a" * 130) + "\";\n"
            long_url_cs = " " * 4 + "// see https://example.com/" + ("x" * 130) + "\n"
            (repo / "src" / "Sample.cs").write_text(
                "class Sample {\n  void M() {\n" + long_cs + long_url_cs + "  }\n}\n",
                encoding="utf-8",
            )
            long_md = "word " * 30 + "\n"
            long_table = "| " + ("col " * 35) + "|\n"
            long_link = "See [docs](https://example.com/" + ("z" * 130) + ") here.\n"
            long_fence = "```\n" + ("f" * 130) + "\n```\n"
            (repo / "README.md").write_text(
                "# Sample\n" + long_md + long_table + long_link + long_fence,
                encoding="utf-8",
            )
            head = _commit(repo, "docs: long lines")

            findings = preflight.run_preflight(repo, base, head)
            ll = [(f["file"], f["line"]) for f in findings if f["rule"] == "LINE-LENGTH"]
            self.assertEqual(ll, [("README.md", 2), ("src/Sample.cs", 3)])

    def test_draft_bom_autolink_headings_and_project_count(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, base = _init_repo(root)
            (repo / "src" / "Sample.cs").write_text("class Sample { int x; }\n", encoding="utf-8")
            head = _commit(repo, "feat: change")

            draft = root / "bad_draft.md"
            content = (
                "## What changes\n"
                "Fixed Item #4 and bare #12 across 99 projects.\n"
                "Ignored code: `Item #5` and `#7`.\n"
                "```md\n"
                "Item #6 and #8\n"
                "```\n"
                "## Layer\n"
                "Framework\n"
            )
            draft.write_bytes(b"\xef\xbb\xbf" + content.encode("utf-8"))

            findings = preflight.run_preflight(repo, base, head, draft=draft, repo_kind="core")
            rules = [f["rule"] for f in findings]
            self.assertIn("DRAFT-BOM", rules)
            self.assertEqual(rules.count("DRAFT-AUTOLINK"), 2)
            self.assertEqual(rules.count("DRAFT-HEADING"), 3)
            self.assertIn("DRAFT-PROJECT-COUNT", rules)

    def test_draft_stale_sha_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, base = _init_repo(root)
            (repo / "src" / "Sample.cs").write_text("class Sample { int a; }\n", encoding="utf-8")
            first = _commit(repo, "feat: first")
            (repo / "src" / "Sample.cs").write_text("class Sample { int a; int b; }\n", encoding="utf-8")
            head = _commit(repo, "feat: second")

            draft = root / "draft.md"
            extra = (
                f"Stale mention: {first[:10]}\n"
                f"Prior commit was {first[:10]} (allowed).\n"
                f"Head commit: {head[:10]}\n"
            )
            draft.write_text(_valid_draft(head, base, extra=extra), encoding="utf-8")

            findings = preflight.run_preflight(repo, base, head, draft=draft, repo_kind="core")
            stale = [f for f in findings if f["rule"] == "DRAFT-STALE-SHA"]
            self.assertEqual(len(stale), 1)
            self.assertIn(first[:10], stale[0]["message"])

    def test_cs_smells_lock_event_await_and_single_line_false_positive_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, base = _init_repo(root)
            (repo / "src" / "Sample.cs").write_text(
                "class Sample\n"
                "{\n"
                "    private readonly object _gate = new();\n"
                "    public async Task Bad()\n"
                "    {\n"
                "        lock (_gate)\n"
                "        {\n"
                "            GameEvents.Fire();\n"
                "        }\n"
                "        Saves.Atomically(async () =>\n"
                "        {\n"
                "            await Task.Yield();\n"
                "        });\n"
                "        MutateRoster(() =>\n"
                "        {\n"
                "            GameEvents.Roster();\n"
                "        });\n"
                "    }\n"
                "    public async Task Good()\n"
                "    {\n"
                "        lock (_gate) { var x = 1; } await Task.Yield();\n"
                "        Saves.Atomically(() => { var y = 2; }); GameEvents.After();\n"
                "    }\n"
                "}\n",
                encoding="utf-8",
            )
            head = _commit(repo, "feat: locks")

            findings = preflight.run_preflight(repo, base, head)
            lock_lines = sorted(f["line"] for f in findings if f["rule"] == "LOCK-CALL-OR-AWAIT")
            self.assertEqual(lock_lines, [8, 12, 16])

    def test_cs_smells_disconnected_and_public_volatile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, base = _init_repo(root)
            (repo / "src" / "Sample.cs").write_text(
                "public class Sample\n"
                "{\n"
                "    public volatile bool BadFlag;\n"
                "    public static volatile int BadStatic;\n"
                "    private volatile bool OkFlag;\n"
                "    private sealed class View\n"
                "    {\n"
                "        public volatile bool OkNestedPrivate;\n"
                "    }\n"
                "    sealed class DefaultNested\n"
                "    {\n"
                "        public volatile bool OkNestedDefault;\n"
                "    }\n"
                "    static bool Disconnected(Exception ex) => false;\n"
                "    void Use(Exception ex)\n"
                "    {\n"
                "        if (Disconnected(ex)) return;\n"
                "    }\n"
                "}\n",
                encoding="utf-8",
            )
            head = _commit(repo, "feat: smells")

            findings = preflight.run_preflight(repo, base, head)
            vol_lines = sorted(f["line"] for f in findings if f["rule"] == "PUBLIC-VOLATILE")
            disc_lines = sorted(f["line"] for f in findings if f["rule"] == "DISCONNECTED-CALL")
            self.assertEqual(vol_lines, [3, 4])
            self.assertEqual(disc_lines, [17])

    def test_draft_layer_mismatch_when_src_touched(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, base = _init_repo(root)
            (repo / "src" / "Sample.cs").write_text("class Sample { int y; }\n", encoding="utf-8", newline="\n")
            head = _commit(repo, "feat: touch src")

            # ## Layer: Module with src/ file -> error
            bad_section = root / "bad_section.md"
            bad_section.write_text(
                _valid_draft(head, base).replace("Framework (src/)", "Module"),
                encoding="utf-8",
                newline="\n",
            )
            f1 = preflight.run_preflight(repo, base, head, draft=bad_section, repo_kind="core")
            self.assertEqual([f["rule"] for f in f1 if f["rule"] == "DRAFT-LAYER-MISMATCH"], ["DRAFT-LAYER-MISMATCH"])
            self.assertEqual(preflight.compute_exit_code(f1, warn_only=True), 1)

            # Inline Layer: Module with src/ file -> error
            bad_inline = root / "bad_inline.md"
            bad_inline.write_text(
                _valid_draft(head, base, extra="Layer: Module\n"),
                encoding="utf-8",
                newline="\n",
            )
            f2 = preflight.run_preflight(repo, base, head, draft=bad_inline, repo_kind="core")
            self.assertEqual([f["rule"] for f in f2 if f["rule"] == "DRAFT-LAYER-MISMATCH"], ["DRAFT-LAYER-MISMATCH"])

            # Framework + Module with src/ file -> clean
            ok_both = root / "ok_both.md"
            ok_both.write_text(
                _valid_draft(head, base).replace("Framework (src/)", "Framework + Module"),
                encoding="utf-8",
                newline="\n",
            )
            f3 = preflight.run_preflight(repo, base, head, draft=ok_both, repo_kind="core")
            self.assertFalse(any(f["rule"] == "DRAFT-LAYER-MISMATCH" for f in f3))

            # Module-only diff with Layer: Module -> clean
            repo2, base2 = _init_repo(Path(tempfile.mkdtemp(dir=tmp)))
            (repo2 / "Modules" / "Core").mkdir(parents=True)
            (repo2 / "Modules" / "Core" / "M.cs").write_text("class M {}\n", encoding="utf-8", newline="\n")
            head2 = _commit(repo2, "feat: module only")
            mod_draft = root / "mod_draft.md"
            mod_draft.write_text(
                _valid_draft(head2, base2).replace("Framework (src/)", "Module"),
                encoding="utf-8",
                newline="\n",
            )
            f4 = preflight.run_preflight(repo2, base2, head2, draft=mod_draft, repo_kind="core")
            self.assertFalse(any(f["rule"] == "DRAFT-LAYER-MISMATCH" for f in f4))

    def test_warn_only_exit_code_and_text_format(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, base = _init_repo(root)
            (repo / "src" / "Sample.cs").write_text(
                "class Sample\n"
                "{\n"
                "    void Use(Exception ex)\n"
                "    {\n"
                "        if (Disconnected(ex)) return;\n"
                "    }\n"
                "}\n",
                encoding="utf-8",
                newline="\n",
            )
            head = _commit(repo, "feat: warn only")

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc_strict = preflight.main(["--repo", str(repo), "--base", base, "--head", head])
            self.assertEqual(rc_strict, 1)
            self.assertIn("src/Sample.cs:5 [DISCONNECTED-CALL]", buf.getvalue())

            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc_warn = preflight.main(["--repo", str(repo), "--base", base, "--head", head, "--warn-only"])
            self.assertEqual(rc_warn, 0)


if __name__ == "__main__":
    unittest.main()
