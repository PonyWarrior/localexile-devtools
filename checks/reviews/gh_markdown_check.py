#!/usr/bin/env python3
"""Pre-send validation and GitHub GFM /markdown preview gate for PR/issue text."""
from __future__ import annotations

import html
import json
import re
import subprocess
import urllib.request
from typing import Iterable

_ISSUE_LINK_RE = re.compile(
    r"<a\b(?P<attrs>[^>]*)>(?P<label>.*?)</a>",
    re.IGNORECASE | re.DOTALL,
)
_CLASS_ISSUE_LINK_RE = re.compile(r'\bclass\s*=\s*"[^"]*\bissue-link\b[^"]*"', re.IGNORECASE)
_HOVERCARD_ISSUE_RE = re.compile(
    r'\bdata-hovercard-type\s*=\s*"(?:issue|pull_request)"',
    re.IGNORECASE,
)
_BARE_HASH_LABEL_RE = re.compile(r"^#(\d+)$")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_FORBIDDEN_PREFIX_RE = re.compile(
    r"\b(?:optional|item|finding|point|bug|round|step|check|test|case)\s*$",
    re.IGNORECASE,
)
_EXPLICIT_REF_PREFIX_RE = re.compile(
    r"(?:\b(?:PR|pull\s+request|issue)\s+|#)$",
    re.IGNORECASE,
)
_LOW_BARE_MAX = 20


def validate_local(body: str) -> list[str]:
    """Run offline sanity checks on markdown text; return list of error strings."""
    errors: list[str] = []
    if body.startswith("\ufeff"):
        errors.append("pos 0: UTF-8 BOM (U+FEFF) is forbidden")
    if not body or not body.strip():
        errors.append("body is empty or whitespace-only")
        return errors

    lines = body.replace("\r\n", "\n").split("\n")
    in_fence = False
    fence_start_line = 0
    for lineno, line in enumerate(lines, 1):
        if line.lstrip().startswith("```"):
            if not in_fence:
                in_fence = True
                fence_start_line = lineno
            else:
                in_fence = False
            continue
        if not in_fence:
            cleaned = re.sub(r"``(?:(?!``).)*``", "", line)
            if cleaned.count("`") % 2 != 0:
                errors.append(f"line {lineno}: unclosed inline backtick ({line.count('`')} backticks)")
    if in_fence:
        errors.append(f"line {fence_start_line}: unclosed ``` fenced code block")
    return errors


def render_github_markdown(body: str, repo: str, token: str | None = None) -> str:
    """Render markdown via GitHub POST /markdown (mode=gfm, context=<repo>)."""
    if token is None:
        token = subprocess.check_output(["gh", "auth", "token"], text=True).strip()
    payload = json.dumps(
        {"text": body, "mode": "gfm", "context": repo},
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://api.github.com/markdown",
        data=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json; charset=utf-8",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        method="POST",
    )
    with urllib.request.urlopen(req) as resp:
        return resp.read().decode("utf-8")


def _plain_prefix_before(rendered_html: str, start: int, window: int = 80) -> str:
    snippet = rendered_html[max(0, start - window):start]
    # Keep only text after the last block boundary so prior paragraphs/lines don't bleed in.
    snippet = re.split(r"(?:\n|</?(?:p|li|tr|td|th|h[1-6]|br|div|blockquote)\b[^>]*>)", snippet, flags=re.IGNORECASE)[-1]
    snippet = _HTML_TAG_RE.sub("", snippet)
    return html.unescape(snippet)


def find_accidental_issue_links(
    rendered_html: str,
    allow_issue_links: Iterable[int] | None = None,
) -> list[str]:
    """Inspect rendered GitHub HTML for accidental auto-linked #N issue/PR references."""
    allowed = set(allow_issue_links or ())
    errors: list[str] = []
    for match in _ISSUE_LINK_RE.finditer(rendered_html):
        attrs = match.group("attrs")
        if not (_CLASS_ISSUE_LINK_RE.search(attrs) or _HOVERCARD_ISSUE_RE.search(attrs)):
            continue
        label_text = html.unescape(_HTML_TAG_RE.sub("", match.group("label"))).strip()
        num_match = _BARE_HASH_LABEL_RE.match(label_text)
        if not num_match:
            continue
        num = int(num_match.group(1))
        if num in allowed:
            continue
        prefix = _plain_prefix_before(rendered_html, match.start())
        if _FORBIDDEN_PREFIX_RE.search(prefix):
            word = prefix.rstrip().split()[-1] if prefix.strip() else ""
            errors.append(
                f"accidental GitHub auto-link '{word} #{num}' "
                f"(write '{word} {num}' or pass --allow-issue-link {num})"
            )
        elif 1 <= num <= _LOW_BARE_MAX and not _EXPLICIT_REF_PREFIX_RE.search(prefix):
            ctx = prefix.strip()[-24:]
            errors.append(
                f"bare low GitHub auto-link '#{num}' near '{ctx}' "
                f"(prefix with 'PR '/'issue ', remove '#', or pass --allow-issue-link {num})"
            )
    return errors


def check_markdown(
    body: str,
    repo: str,
    allow_issue_links: set[int] | None = None,
    skip_api: bool = False,
) -> str:
    """Validate markdown locally and (unless skip_api) via GitHub POST /markdown.

    Returns the rendered HTML string (empty string when skip_api=True).
    Raises ValueError with all detected issues on failure.
    """
    errors = validate_local(body)
    rendered = ""
    if not errors and not skip_api:
        if not repo or "/" not in repo:
            raise ValueError(f"Expected repo as 'owner/repo', got {repo!r}")
        rendered = render_github_markdown(body, repo)
        errors.extend(find_accidental_issue_links(rendered, allow_issue_links))
    if errors:
        raise ValueError("Markdown check failed:\n  " + "\n  ".join(errors[:15]))
    return rendered
