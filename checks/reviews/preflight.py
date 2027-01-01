#!/usr/bin/env python3
"""Mechanical preflight checks run before LLM diff/hardening reviews.

Usage:
  python checks/reviews/preflight.py --repo <path> --base <sha> [--head HEAD]
      [--draft <pr-draft.md>] [--repo-kind core|lece|mods|waypoint] [--warn-only] [--json]

Exit codes:
  0  clean (or warnings-only when --warn-only is set)
  1  errors present, or warnings present without --warn-only
  2  usage / git invocation error
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Iterable

SCRIPT_DIR = Path(__file__).resolve().parent


def _load_item_hash_re() -> re.Pattern[str]:
    """Reuse _ITEM_HASH_RE from post-review.py (sibling or review/post-review.py)."""
    candidates = (
        SCRIPT_DIR / "post-review.py",
        SCRIPT_DIR.parents[1] / "review" / "post-review.py",
    )
    post_review = next((p for p in candidates if p.is_file()), candidates[0])
    spec = importlib.util.spec_from_file_location("_preflight_post_review", post_review)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load {post_review}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod._ITEM_HASH_RE


ITEM_HASH_RE = _load_item_hash_re()
BARE_HASH_RE = re.compile(r"(?<![A-Za-z0-9_&#/])#[1-9]\d?\b")
URL_RE = re.compile(r"https?://\S+")
MD_LINK_TARGET_RE = re.compile(r"\]\([^)\s]+\)")
HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
DIFF_CHECK_RE = re.compile(r"^(?P<path>.+?):(?P<line>\d+):\s*(?P<msg>.+)$")

REQUIRED_DRAFT_HEADINGS = (
    "What changes",
    "Layer",
    "Issue",
    "Checks",
    "For the reviewer",
)

PROJECT_COUNT_RE = re.compile(r"\b(\d+)\s+projects?\b", re.IGNORECASE)
LAYER_INLINE_RE = re.compile(r"\blayer\s*:\s*module\b(?!\s*\+|\s*/)", re.IGNORECASE)
LAYER_FRAMEWORK_RE = re.compile(r"\b(?:framework|src/)\b", re.IGNORECASE)
LAYER_MODULE_RE = re.compile(r"\bmodule\b", re.IGNORECASE)
LAYER_NAME_RE = re.compile(r"\b(?:framework|module|league|mod)\b", re.IGNORECASE)
BACKTICK_PATH_RE = re.compile(
    r"`([A-Za-z0-9_.\-/]+/[A-Za-z0-9_.\-]+\.(?:cs|cpp|hpp|h|c|py|ps1|sql|json))(?::\d+(?:-\d+)?)?`"
)
CHECKED_BOX_RE = re.compile(r"\[[xX]\]")
BASE_COMMIT_RE = re.compile(r"\bbase\s+commit\b[^\n]*?\b[0-9a-f]{7,40}\b", re.IGNORECASE)
HEAD_COMMIT_RE = re.compile(r"\bhead\s+commit\b[^\n]*?\b[0-9a-f]{7,40}\b", re.IGNORECASE)
HEX_SHA_RE = re.compile(r"\b([0-9a-f]{7,40})\b", re.IGNORECASE)
PRIOR_LABEL_RE = re.compile(r"\b(?:base|prior|previous|prev|superseded|before|old|original|from)\b", re.IGNORECASE)

LINE_LENGTH_EXTS = (".cs", ".md", ".cpp", ".hpp")
MAX_LINE_LENGTH = 120

BLOCK_OPENER_RE = re.compile(r"\b(?:lock\s*\(|Saves\.Atomically\s*\(|MutateRoster\s*\()")
BAD_IN_LOCK_RE = re.compile(r"\b(?:GameEvents\.|await\b)")
DISCONNECTED_CALL_RE = re.compile(r"\bDisconnected\s*\(")
DISCONNECTED_DECL_RE = re.compile(
    r"^\s*(?:(?:public|private|protected|internal|static|override|virtual|sealed|new)\s+)+"
    r"[\w<>\[\],.?]+\s+Disconnected\s*\("
)
PUBLIC_VOLATILE_RE = re.compile(r"\bpublic\s+(?:(?:static|readonly|new)\s+)*volatile\b")
TEST_LINE_REF_RE = re.compile(r"\b[\w.-]+\.cs:\d+\b")
MERGE_CONFLICT_PATH_RE = re.compile(r"^CONFLICT\s*\([^)]*\):\s*(?:Merge conflict in|.*?\bin\s+)(.+?)\s*$")
TYPE_DECL_RE = re.compile(
    r"^\s*(?:(?P<vis>public|private|protected|internal|file)\s+|(?:static|sealed|abstract|partial|readonly|ref|unsafe|new)\s+)*"
    r"(?:class|struct|interface|record(?:\s+(?:class|struct))?)\s+[A-Za-z_]\w*"
)

# Replace string literals and line comments while keeping line structure and length predictable.
_CS_NOISE_RE = re.compile(
    r"//[^\n]*"
    r"|/\*.*?\*/"
    r'|@"(?:""|[^"])*"'
    r'|"(?:\\.|[^"\\])*"'
    r"|'(?:\\.|[^'\\])*'",
    re.DOTALL,
)


def strip_cs_noise(line: str) -> str:
    """Blank out C# comments and string literals on a single line."""
    return _CS_NOISE_RE.sub(lambda m: " " * len(m.group(0)), line)


def strip_cs_noise_multiline(lines: list[str]) -> list[str]:
    """Strip C# comments and string literals across a full file, preserving line count."""
    text = "\n".join(lines)

    def _blank(m: re.Match[str]) -> str:
        return "".join("\n" if ch == "\n" else " " for ch in m.group(0))

    return _CS_NOISE_RE.sub(_blank, text).split("\n")


def _mask_markdown_code(text: str) -> str:
    """Replace fenced code blocks, inline code spans, and link targets while preserving newlines."""
    def _preserve_newlines(m: re.Match[str]) -> str:
        return "".join("\n" if ch == "\n" else " " for ch in m.group(0))

    masked = re.sub(r"(?m)^([ \t]*)(```|~~~).*?^\1\2[ \t]*$", _preserve_newlines, text, flags=re.DOTALL)
    masked = re.sub(r"`[^`\n]+`", _preserve_newlines, masked)
    masked = MD_LINK_TARGET_RE.sub(lambda m: "](" + " " * (len(m.group(0)) - 3) + ")", masked)
    return masked


def finding(file: str, line: int, severity: str, rule: str, message: str) -> dict:
    return {
        "file": file.replace("\\", "/"),
        "line": int(line),
        "severity": severity,
        "rule": rule,
        "message": message,
    }


def run_git(repo: Path, args: list[str], check: bool = True) -> subprocess.CompletedProcess[str]:
    cmd = ["git", "-C", str(repo), *args]
    return subprocess.run(cmd, check=check, capture_output=True, text=True, encoding="utf-8", errors="replace")


def resolve_ref(repo: Path, ref: str) -> str:
    res = run_git(repo, ["rev-parse", "--verify", f"{ref}^{{commit}}"], check=False)
    if res.returncode != 0:
        raise RuntimeError(f"Invalid git ref '{ref}': {res.stderr.strip()}")
    return res.stdout.strip()


def get_added_lines(repo: Path, base: str, head: str) -> dict[str, list[tuple[int, str]]]:
    """Return {path: [(1-based line_no, text), ...]} for added lines in base..head."""
    out = run_git(repo, ["-c", "core.quotePath=false", "diff", "--unified=0", "--no-color", "--no-renames",
                         f"{base}..{head}"]).stdout
    files: dict[str, list[tuple[int, str]]] = {}
    path: str | None = None
    line_no = 0
    for raw in out.split("\n"):
        if raw.startswith("+++ "):
            target = raw[4:].strip().strip('"')
            path = None if target == "/dev/null" else (target[2:] if target.startswith("b/") else target)
        elif raw.startswith("@@"):
            m = HUNK_RE.match(raw)
            line_no = int(m.group(1)) if m else 0
        elif raw.startswith("+") and not raw.startswith("+++") and path:
            files.setdefault(path, []).append((line_no, raw[1:].rstrip("\r")))
            line_no += 1
    return files


def get_file_at(repo: Path, head: str, path: str) -> list[str]:
    res = run_git(repo, ["show", f"{head}:{path}"], check=False)
    if res.returncode != 0:
        return []
    return res.stdout.replace("\r\n", "\n").split("\n")


def is_test_path(path: str) -> bool:
    lower = path.replace("\\", "/").lower()
    return lower.startswith("tests/") or "/tests/" in lower


def check_git_diff_check(repo: Path, base: str, head: str) -> list[dict]:
    res = run_git(repo, ["-c", "core.quotePath=false", "diff", "--check", f"{base}..{head}"], check=False)
    if res.returncode == 0:
        return []
    findings: list[dict] = []
    for raw in res.stdout.splitlines():
        if raw.startswith(("+", "-", " ")):
            continue
        m = DIFF_CHECK_RE.match(raw)
        if m:
            findings.append(finding(m.group("path"), int(m.group("line")), "error", "GIT-DIFF-CHECK", m.group("msg")))
    return findings


def check_core_tests(repo: Path, base: str, head: str) -> list[dict]:
    out = run_git(repo, ["diff", "--name-status", "-z", "--no-renames", f"{base}..{head}"]).stdout
    fields = iter(out.split("\0"))
    findings: list[dict] = []
    for status, path in zip(fields, fields):
        if not path or status == "D":
            continue
        if is_test_path(path):
            findings.append(finding(
                path, 1, "error", "CORE-TESTS-MODIFIED",
                "core repo diff modifies a file under tests/ (keep tests local unless extra-tests override)",
            ))
    return findings


def _markdown_fenced_lines(lines: list[str]) -> set[int]:
    fenced_nos: set[int] = set()
    in_fence = False
    for idx, line in enumerate(lines, 1):
        if line.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence
            fenced_nos.add(idx)
        elif in_fence:
            fenced_nos.add(idx)
    return fenced_nos


def check_line_lengths(
    added_by_file: dict[str, list[tuple[int, str]]],
    read_file,
) -> list[dict]:
    findings: list[dict] = []
    for path, lines in added_by_file.items():
        if not path.lower().endswith(LINE_LENGTH_EXTS):
            continue
        is_md = path.lower().endswith(".md")
        fenced = _markdown_fenced_lines(read_file(path)) if is_md else set()
        for line_no, text in lines:
            if len(text) <= MAX_LINE_LENGTH:
                continue
            if is_md:
                if line_no in fenced:
                    continue
                stripped = text.strip()
                if not stripped or stripped.startswith("|"):
                    continue
                if len(MD_LINK_TARGET_RE.sub("]()", text)) <= MAX_LINE_LENGTH:
                    continue
                if " " not in re.sub(r"^[-*]\s+", "", stripped):
                    continue
            else:
                if len(URL_RE.sub("", text)) <= MAX_LINE_LENGTH:
                    continue
            findings.append(finding(
                path, line_no, "warning", "LINE-LENGTH",
                f"line length {len(text)} exceeds {MAX_LINE_LENGTH} chars",
            ))
    return findings


def _branch_commit_shas(repo: Path, base: str, head: str) -> tuple[str, str, set[str]]:
    base_sha = resolve_ref(repo, base)
    head_sha = resolve_ref(repo, head)
    log_out = run_git(repo, ["log", "--format=%H", f"{base_sha}..{head_sha}"], check=False).stdout
    shas = {s.strip().lower() for s in log_out.splitlines() if s.strip()}
    shas.add(base_sha.lower())
    shas.add(head_sha.lower())
    return base_sha.lower(), head_sha.lower(), shas


def _count_slnx_projects(slnx_path: Path) -> int | None:
    if not slnx_path.is_file():
        return None
    text = slnx_path.read_text(encoding="utf-8", errors="replace")
    return text.count("<Project ")


def check_draft(
    draft_path: Path,
    base_sha: str,
    head_sha: str,
    branch_shas: set[str],
    repo_kind: str | None,
    repo: Path,
    changed_files: Iterable[str] = (),
) -> list[dict]:
    findings: list[dict] = []
    name = str(draft_path)
    raw = draft_path.read_bytes()

    if raw.startswith(b"\xef\xbb\xbf"):
        findings.append(finding(name, 1, "error", "DRAFT-BOM", "PR draft starts with UTF-8 BOM"))
        raw = raw[3:]

    text = raw.decode("utf-8", errors="replace").replace("\r\n", "\n")
    lines = text.split("\n")
    if len(text.strip()) > 120 and text.count("\n") < 3:
        findings.append(finding(
            name, 1, "error", "DRAFT-COLLAPSED-NEWLINES",
            f"PR draft has {len(text.strip())} chars across {text.count(chr(10)) + 1} line(s) (newlines collapsed?)",
        ))
    masked = _mask_markdown_code(text)
    masked_lines = masked.split("\n")

    # Check accidental GitHub auto-links (reusing post-review.py _ITEM_HASH_RE plus bare #1..#99).
    for line_no, mline in enumerate(masked_lines, 1):
        seen_spans: set[tuple[int, int]] = set()
        for m in ITEM_HASH_RE.finditer(mline):
            seen_spans.add(m.span())
            findings.append(finding(
                name, line_no, "error", "DRAFT-AUTOLINK",
                f"accidental GitHub auto-link '{m.group(0)}' (use 'item N' instead of '#N')",
            ))
        # Skip markdown heading hashes at the start of a line (no digits immediately after '#', but be safe).
        for m in BARE_HASH_RE.finditer(mline):
            if any(s <= m.start() and m.end() <= e for s, e in seen_spans):
                continue
            findings.append(finding(
                name, line_no, "error", "DRAFT-AUTOLINK",
                f"bare auto-link '{m.group(0)}' (avoid '#N' in PR prose)",
            ))

    # Required template headings (outside fenced code blocks).
    fenced = _markdown_fenced_lines(lines)
    present_headings: set[str] = set()
    for line_no, line in enumerate(lines, 1):
        if line_no in fenced:
            continue
        hm = re.match(r"^##\s+(.+?)\s*#*$", line.strip())
        if hm:
            present_headings.add(hm.group(1).strip().lower())
    for req in REQUIRED_DRAFT_HEADINGS:
        if req.lower() not in present_headings:
            findings.append(finding(
                name, 1, "error", "DRAFT-HEADING",
                f"missing required template heading '## {req}'",
            ))

    # Stale branch SHA check (7-40 hex chars matching a branch commit other than head/base).
    prior_shas = branch_shas - {head_sha, base_sha}
    for line_no, line in enumerate(lines, 1):
        if PRIOR_LABEL_RE.search(line):
            continue
        for m in HEX_SHA_RE.finditer(line):
            tok = m.group(1).lower()
            if not any(ch.isdigit() for ch in tok):
                continue
            if head_sha.startswith(tok) or base_sha.startswith(tok):
                continue
            if any(s.startswith(tok) for s in prior_shas):
                findings.append(finding(
                    name, line_no, "warning", "DRAFT-STALE-SHA",
                    f"stale branch SHA '{m.group(1)}' does not match head {head_sha[:10]}",
                ))

    # Layer mismatch check: Module-only layer when src/ files are touched.
    src_files = sorted(
        p.replace("\\", "/") for p in changed_files if p.replace("\\", "/").startswith("src/")
    )
    if src_files:
        sample = ", ".join(src_files[:3]) + (f", +{len(src_files) - 3} more" if len(src_files) > 3 else "")
        in_layer_section = False
        flagged_lines: set[int] = set()
        for line_no, line in enumerate(lines, 1):
            if line_no in fenced:
                continue
            hm = re.match(r"^##\s+(.+?)\s*#*$", line.strip())
            if hm:
                in_layer_section = hm.group(1).strip().lower() == "layer"
                continue
            mline = masked_lines[line_no - 1]
            if in_layer_section and mline.strip():
                if LAYER_MODULE_RE.search(mline) and not LAYER_FRAMEWORK_RE.search(mline):
                    flagged_lines.add(line_no)
                    findings.append(finding(
                        name, line_no, "error", "DRAFT-LAYER-MISMATCH",
                        f"draft declares Module-only layer but diff touches src/ file(s) ({sample}); "
                        "use 'Framework + Module'",
                    ))
            elif line_no not in flagged_lines and LAYER_INLINE_RE.search(mline):
                if not LAYER_FRAMEWORK_RE.search(mline):
                    findings.append(finding(
                        name, line_no, "error", "DRAFT-LAYER-MISMATCH",
                        f"draft declares 'Layer: Module' but diff touches src/ file(s) ({sample}); "
                        "use 'Framework + Module'",
                    ))

    # Section-scoped checks: ## What changes / ## Layer backticked paths, ## Layer naming, and ## Checks hygiene.
    changed_set = {p.replace("\\", "/") for p in changed_files}
    section_lines: dict[str, list[tuple[int, str]]] = {}
    cur_section: str | None = None
    for line_no, line in enumerate(lines, 1):
        if line_no in fenced:
            continue
        hm = re.match(r"^##\s+(.+?)\s*#*$", line.strip())
        if hm:
            cur_section = hm.group(1).strip().lower()
            section_lines.setdefault(cur_section, [])
            continue
        if cur_section is not None:
            section_lines[cur_section].append((line_no, line))

    for sec in ("what changes", "layer"):
        for line_no, line in section_lines.get(sec, ()):
            for m in BACKTICK_PATH_RE.finditer(line):
                cited = m.group(1).replace("\\", "/")
                if cited in changed_set:
                    continue
                if sec == "layer" and changed_set:
                    findings.append(finding(
                        name, line_no, "error", "DRAFT-BAD-PATH",
                        f"path '{cited}' in ## Layer is not in git diff --name-only",
                    ))
                elif sec == "what changes":
                    exists = run_git(repo, ["cat-file", "-e", f"{head_sha}:{cited}"], check=False).returncode == 0
                    if not exists:
                        findings.append(finding(
                            name, line_no, "error", "DRAFT-BAD-PATH",
                            f"cited path '{cited}' in ## What changes does not exist in diff or repo at HEAD",
                        ))

    layer_entries = [(ln, txt) for ln, txt in section_lines.get("layer", ()) if txt.strip()]
    if layer_entries and not any(LAYER_NAME_RE.search(txt) for _, txt in layer_entries):
        findings.append(finding(
            name, layer_entries[0][0], "error", "DRAFT-LAYER-LABEL",
            "## Layer lists bare paths without naming the layer (Framework, Module, League, or Mod)",
        ))

    if "checks" in section_lines:
        checks_lines = section_lines["checks"]
        checks_text = "\n".join(txt for _, txt in checks_lines)
        has_box = bool(CHECKED_BOX_RE.search(checks_text))
        has_commits = bool(BASE_COMMIT_RE.search(checks_text) and HEAD_COMMIT_RE.search(checks_text))
        if not has_box and not has_commits:
            first_ln = checks_lines[0][0] if checks_lines else 1
            findings.append(finding(
                name, first_ln, "error", "DRAFT-CHECKS-EMPTY",
                "## Checks has neither a checked box ([x]) nor filled Base commit / Head commit",
            ))

    # Project count check for core.
    if repo_kind == "core":
        expected = _count_slnx_projects(repo / "GameServer.slnx")
        if expected is not None:
            for line_no, mline in enumerate(masked_lines, 1):
                for m in PROJECT_COUNT_RE.finditer(mline):
                    actual = int(m.group(1))
                    if actual != expected:
                        findings.append(finding(
                            name, line_no, "error", "DRAFT-PROJECT-COUNT",
                            f"draft states {m.group(0)} but GameServer.slnx has {expected} projects",
                        ))

    return findings


def _find_guarded_block_ranges(clean_lines: list[str]) -> list[tuple[int, int, int]]:
    """Return list of (opener_idx, open_col, end_idx) 0-based spans for lock/Atomically/MutateRoster bodies.

    For single-line brace blocks `{ ... }`, returns (i, col_after_open_brace, i) with caller checking columns.
    """
    ranges: list[tuple[int, int, int]] = []
    n = len(clean_lines)
    for i, line in enumerate(clean_lines):
        m = BLOCK_OPENER_RE.search(line)
        if not m:
            continue
        # Search from opener match for the opening '{' (or single-statement ';').
        search_start = m.end()
        brace_idx = -1
        brace_col = -1
        for j in range(i, min(n, i + 6)):
            segment = clean_lines[j][search_start:] if j == i else clean_lines[j]
            pos = segment.find("{")
            if pos != -1:
                brace_idx = j
                brace_col = (search_start + pos + 1) if j == i else (pos + 1)
                break
            if j == i and segment.strip().endswith(";") and "lock" in m.group(0):
                # Single-statement lock without braces: lock (x) DoThing();
                ranges.append((i, m.end(), i))
                break
            if j > i and clean_lines[j].strip().endswith(";"):
                break
        if brace_idx == -1:
            continue

        depth = 1
        end_idx = brace_idx
        col = brace_col
        for j in range(brace_idx, n):
            seg = clean_lines[j][col:] if j == brace_idx else clean_lines[j]
            closed = False
            for offset, ch in enumerate(seg):
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        end_idx = j
                        closed = True
                        break
            if closed:
                break
            end_idx = j
            col = 0
        ranges.append((i, brace_col if brace_idx == i else 0, end_idx))
        _ = brace_idx
    return ranges


def _extract_block_text(clean_lines: list[str], opener_idx: int, end_idx: int) -> list[tuple[int, str]]:
    """Return [(0-based line_idx, code_inside_block)] starting strictly inside the block body."""
    n = len(clean_lines)
    m = BLOCK_OPENER_RE.search(clean_lines[opener_idx])
    if not m:
        return []
    # Find the opening brace.
    brace_idx = -1
    brace_col = -1
    for j in range(opener_idx, min(n, opener_idx + 6)):
        start = m.end() if j == opener_idx else 0
        pos = clean_lines[j].find("{", start)
        if pos != -1:
            brace_idx = j
            brace_col = pos + 1
            break
    if brace_idx == -1:
        # Single-statement lock (x) stmt; on one line.
        if "lock" in m.group(0):
            tail = clean_lines[opener_idx][m.end():]
            depth = 1
            for k, ch in enumerate(tail):
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0:
                        return [(opener_idx, tail[k + 1:])]
        return []

    depth = 1
    result: list[tuple[int, str]] = []
    for j in range(brace_idx, min(n, end_idx + 1)):
        start = brace_col if j == brace_idx else 0
        seg = clean_lines[j][start:]
        stop = len(seg)
        for k, ch in enumerate(seg):
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    stop = k
                    break
        result.append((j, seg[:stop]))
        if depth == 0:
            break
    return result


def public_type_lines(cleaned_lines: list[str]) -> set[int]:
    """Return 1-based line numbers whose enclosing C# type chain is externally visible (public/protected)."""
    visible: set[int] = set()
    # Stack of (brace_depth_of_type_body, is_externally_visible)
    type_stack: list[tuple[int, bool]] = []
    pending_vis: bool | None = None
    depth = 0
    for idx, code in enumerate(cleaned_lines, 1):
        m = TYPE_DECL_RE.match(code)
        if m:
            vis = m.group("vis")
            parent_vis = type_stack[-1][1] if type_stack else True
            # Top-level default visibility in C# is internal; nested default is private.
            own_vis = vis in ("public", "protected")
            pending_vis = parent_vis and own_vis
        opens = code.count("{")
        if type_stack and type_stack[-1][1]:
            visible.add(idx)
        for ch in code:
            if ch == "{":
                depth += 1
                if pending_vis is not None:
                    type_stack.append((depth, pending_vis))
                    pending_vis = None
            elif ch == "}":
                while type_stack and type_stack[-1][0] == depth:
                    type_stack.pop()
                depth = max(0, depth - 1)
        if pending_vis is not None and ";" in code and opens == 0:
            pending_vis = None
    return visible


def _cs_comment_url_lines(full_lines: list[str]) -> set[int]:
    """Return 1-based line numbers where a C# comment (// or /* ... */) contains an http(s) URL literal."""
    text = "\n".join(full_lines)
    hit_lines: set[int] = set()
    for m in _CS_NOISE_RE.finditer(text):
        tok = m.group(0)
        if not tok.startswith(("//", "/*")):
            continue
        for um in URL_RE.finditer(tok):
            line_no = text.count("\n", 0, m.start() + um.start()) + 1
            hit_lines.add(line_no)
    return hit_lines


def check_merge_conflicts(repo: Path, head_sha: str) -> list[dict]:
    """Read-only merge conflict check against origin/main when origin/main exists."""
    if run_git(repo, ["rev-parse", "--verify", "origin/main^{commit}"], check=False).returncode != 0:
        return []
    res = run_git(repo, ["merge-tree", "--write-tree", "origin/main", head_sha], check=False)
    if res.returncode == 0 or res.returncode != 1:
        return []
    findings: list[dict] = []
    seen: set[str] = set()
    for raw in res.stdout.splitlines():
        m = MERGE_CONFLICT_PATH_RE.match(raw.strip())
        if m:
            cpath = m.group(1).strip()
            if cpath not in seen:
                seen.add(cpath)
                findings.append(finding(
                    cpath, 1, "error", "MERGE-CONFLICT",
                    "merge conflict with origin/main (rebase before pushing)",
                ))
    if not findings:
        findings.append(finding(
            ".", 1, "error", "MERGE-CONFLICT",
            "git merge-tree --write-tree origin/main HEAD reported merge conflicts",
        ))
    return findings


def check_repo_kind_scripts(repo: Path, repo_kind: str | None) -> list[dict]:
    """Run repo-specific deterministic check scripts when present."""
    checks: list[tuple[Path, list[str], str]] = []
    if repo_kind == "lece":
        checks.append((repo / "scripts" / "generate-api-docs.py", ["--check"], "LECE-API-DOCS"))
        checks.append((repo / "scripts" / "generate-address-table.py", ["--check"], "LECE-ADDRESS-TABLE"))
    elif repo_kind == "waypoint":
        checks.append((repo / "tools" / "missing-translations.py", [], "WAYPOINT-MISSING-TRANSLATIONS"))
    findings: list[dict] = []
    for script, extra_args, rule in checks:
        if not script.is_file():
            continue
        res = subprocess.run(
            [sys.executable, str(script), *extra_args],
            cwd=str(repo),
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if res.returncode != 0:
            detail = next(
                (ln.strip() for ln in (res.stdout + "\n" + res.stderr).splitlines() if ln.strip()),
                f"exited with code {res.returncode}",
            )
            rel = str(script.relative_to(repo)).replace("\\", "/")
            findings.append(finding(rel, 1, "error", rule, detail[:200]))
    return findings


def check_cs_smells(
    added_by_file: dict[str, list[tuple[int, str]]],
    read_file,
    repo_kind: str | None = None,
) -> list[dict]:
    findings: list[dict] = []
    for path, lines in added_by_file.items():
        if not path.lower().endswith(".cs"):
            continue
        added_nos = {no for no, _ in lines}
        full_lines = read_file(path)
        cleaned_full = strip_cs_noise_multiline(full_lines) if full_lines else None
        ext_visible_lines = public_type_lines(cleaned_full) if cleaned_full is not None else None
        comment_url_lines = _cs_comment_url_lines(full_lines) if (repo_kind == "core" and full_lines) else set()

        # Line-level smells on added lines.
        for line_no, text in lines:
            if line_no in comment_url_lines:
                findings.append(finding(
                    path, line_no, "error", "CS-COMMENT-URL",
                    "URL literal in C# comment fails Docs scan (remove or avoid http(s):// in comments)",
                ))
            if is_test_path(path):
                m_ref = TEST_LINE_REF_RE.search(text)
                if m_ref:
                    findings.append(finding(
                        path, line_no, "warning", "TEST-HARDCODED-LINE-REF",
                        f"hardcoded line reference '{m_ref.group(0)}' in test (cite symbol name instead)",
                    ))
            code = strip_cs_noise(text)
            if not code.strip():
                continue
            if PUBLIC_VOLATILE_RE.search(code) and (ext_visible_lines is None or line_no in ext_visible_lines):
                findings.append(finding(
                    path, line_no, "error", "PUBLIC-VOLATILE",
                    "public volatile field breaks ECMA-335 ABI (modreq(IsVolatile)); use Volatile.Read/Volatile.Write",
                ))
            if not is_test_path(path) and DISCONNECTED_CALL_RE.search(code) and not DISCONNECTED_DECL_RE.search(code):
                findings.append(finding(
                    path, line_no, "warning", "DISCONNECTED-CALL",
                    "Disconnected() call: verify narrowed exception checks vs unconditional IsOutputFailure",
                ))

        if is_test_path(path):
            continue

        # Multi-line brace-aware scan for GameEvents. or await inside lock/Atomically/MutateRoster.
        if not full_lines:
            continue
        clean_lines = cleaned_full if cleaned_full is not None else strip_cs_noise_multiline(full_lines)
        reported_lock_hits: set[int] = set()
        for opener_idx, _col, end_idx in _find_guarded_block_ranges(clean_lines):
            if not any((ln + 1) in added_nos for ln in range(opener_idx, end_idx + 1)):
                continue
            for body_idx, body_code in _extract_block_text(clean_lines, opener_idx, end_idx):
                hit_line = body_idx + 1
                if hit_line in reported_lock_hits:
                    continue
                m = BAD_IN_LOCK_RE.search(body_code)
                if m:
                    reported_lock_hits.add(hit_line)
                    token = m.group(0)
                    findings.append(finding(
                        path, hit_line, "warning", "LOCK-CALL-OR-AWAIT",
                        f"'{token}' inside lock / Saves.Atomically / MutateRoster block",
                    ))
    return findings


def run_preflight(
    repo: Path,
    base: str,
    head: str = "HEAD",
    draft: Path | None = None,
    repo_kind: str | None = None,
) -> list[dict]:
    base_sha, head_sha, branch_shas = _branch_commit_shas(repo, base, head)
    added_by_file = get_added_lines(repo, base_sha, head_sha)
    cache: dict[str, list[str]] = {}

    def read_file(path: str) -> list[str]:
        if path not in cache:
            cache[path] = get_file_at(repo, head_sha, path)
        return cache[path]

    findings: list[dict] = []
    findings.extend(check_git_diff_check(repo, base_sha, head_sha))
    findings.extend(check_merge_conflicts(repo, head_sha))
    if repo_kind == "core":
        findings.extend(check_core_tests(repo, base_sha, head_sha))
    findings.extend(check_repo_kind_scripts(repo, repo_kind))
    findings.extend(check_line_lengths(added_by_file, read_file))
    if draft is not None:
        changed_out = run_git(repo, ["diff", "--name-only", "--no-renames", f"{base_sha}..{head_sha}"]).stdout
        changed_files = [p.strip() for p in changed_out.splitlines() if p.strip()]
        findings.extend(check_draft(
            draft, base_sha, head_sha, branch_shas, repo_kind, repo, changed_files=changed_files
        ))
    findings.extend(check_cs_smells(added_by_file, read_file, repo_kind=repo_kind))
    return findings


def compute_exit_code(findings: Iterable[dict], warn_only: bool = False) -> int:
    has_error = False
    has_warning = False
    for f in findings:
        if f["severity"] == "error":
            has_error = True
        elif f["severity"] == "warning":
            has_warning = True
    if has_error:
        return 1
    if has_warning and not warn_only:
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Mechanical preflight checks before LLM code/hardening reviews.")
    ap.add_argument("--repo", required=True, help="Path to git repository checkout")
    ap.add_argument("--base", required=True, help="Base commit/ref")
    ap.add_argument("--head", default="HEAD", help="Head commit/ref (default: HEAD)")
    ap.add_argument("--draft", help="Optional path to PR draft markdown file")
    ap.add_argument("--repo-kind", choices=["core", "lece", "mods", "waypoint"], help="Repository kind for specialized checks")
    ap.add_argument("--warn-only", action="store_true", help="Exit 0 when only warnings are found")
    ap.add_argument("--json", action="store_true", dest="as_json", help="Output findings as JSON")
    args = ap.parse_args(argv)

    repo = Path(args.repo)
    draft = Path(args.draft) if args.draft else None
    try:
        findings = run_preflight(repo, args.base, args.head, draft=draft, repo_kind=args.repo_kind)
    except Exception as exc:
        if args.as_json:
            print(json.dumps({"ok": False, "exit_code": 2, "error": str(exc), "findings": []}, indent=2))
        else:
            print(f"preflight: error: {exc}", file=sys.stderr)
        return 2

    errors = sum(1 for f in findings if f["severity"] == "error")
    warnings = sum(1 for f in findings if f["severity"] == "warning")
    exit_code = compute_exit_code(findings, warn_only=args.warn_only)

    if args.as_json:
        print(json.dumps({
            "ok": exit_code == 0,
            "exit_code": exit_code,
            "errors": errors,
            "warnings": warnings,
            "findings": findings,
        }, indent=2))
    else:
        for f in findings:
            print(f"{f['file']}:{f['line']} [{f['rule']}] {f['message']}")
        if not findings:
            print("preflight: clean")
        else:
            print(f"preflight: {errors} error(s), {warnings} warning(s)")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
