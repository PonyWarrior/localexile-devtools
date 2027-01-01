#!/usr/bin/env python3
"""Post or edit a GitHub PR/issue comment or PR body from a UTF-8 no-BOM file after preview gate."""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from gh_markdown_check import check_markdown


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Validate markdown with GitHub POST /markdown before posting via gh."
    )
    ap.add_argument("--repo", required=True, help="Repository in owner/repo format")
    ap.add_argument("--number", required=True, type=int, help="PR or issue number")
    ap.add_argument("--body-file", required=True, help="UTF-8 (no BOM) markdown file")
    ap.add_argument(
        "--target",
        choices=["pr-comment", "issue-comment", "pr-body"],
        default="pr-comment",
        help="What to post or update (default: pr-comment)",
    )
    ap.add_argument(
        "--edit-last",
        action="store_true",
        help="Pass --edit-last to gh pr/issue comment",
    )
    ap.add_argument(
        "--allow-issue-link",
        type=int,
        action="append",
        default=[],
        help="Allow auto-linked #N issue/PR reference (repeatable)",
    )
    ap.add_argument(
        "--preview-only",
        action="store_true",
        help="Run local and GitHub /markdown preview checks only; do not post",
    )
    ap.add_argument(
        "--skip-api",
        action="store_true",
        help="Skip GitHub POST /markdown API call (local checks only)",
    )
    args = ap.parse_args()

    if args.edit_last and args.target == "pr-body":
        ap.error("--edit-last cannot be used with --target pr-body")

    body_path = Path(args.body_file)
    body = body_path.read_text(encoding="utf-8")
    check_markdown(
        body,
        args.repo,
        allow_issue_links=set(args.allow_issue_link),
        skip_api=args.skip_api,
    )

    if args.preview_only:
        print(f"OK preview {args.repo}#{args.number} target={args.target} len={len(body)}")
        return 0

    if args.target == "pr-comment":
        cmd = ["gh", "pr", "comment", str(args.number), "--repo", args.repo, "--body-file", str(body_path)]
        if args.edit_last:
            cmd.append("--edit-last")
    elif args.target == "issue-comment":
        cmd = ["gh", "issue", "comment", str(args.number), "--repo", args.repo, "--body-file", str(body_path)]
        if args.edit_last:
            cmd.append("--edit-last")
    else:
        cmd = ["gh", "pr", "edit", str(args.number), "--repo", args.repo, "--body-file", str(body_path)]

    result = subprocess.run(cmd)
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
