#!/usr/bin/env python3
"""Post or update a GitHub PR review from a UTF-8 body file with strict anti-mangling checks."""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

_CHECKS_REVIEWS_DIR = Path(__file__).resolve().parents[1] / "checks" / "reviews"
if _CHECKS_REVIEWS_DIR.is_dir() and str(_CHECKS_REVIEWS_DIR) not in sys.path:
    sys.path.insert(0, str(_CHECKS_REVIEWS_DIR))

from gh_markdown_check import check_markdown  # noqa: E402

_ITEM_HASH_RE = re.compile(r"\b(?:R\d+|Round\s+\d+|Sweep\s+\d+|Item|Finding|Point|Bug|Issue)\s+#\d{1,3}\b", re.IGNORECASE)
_CODE_SPAN_RE = re.compile(r"`([^`\n]+)`")
_CODE_PATH_RE = re.compile(r"^(?:[A-Za-z0-9_.-]+[/\\])*[A-Za-z0-9_.-]+\.(?:xaml\.cs|axaml\.cs|cs)$")
_LINE_SUFFIX_RE = re.compile(r"(?::\d+(?:-\d+)?|#L\d+(?:-L?\d+)?)$")
_SKIP_WALK_DIRS = {".git", "bin", "obj", "node_modules", ".vs", "__pycache__"}


def _collect_repo_files(repo_dir: Path) -> tuple[set[str], set[str]]:
    rel_paths: set[str] = set()
    try:
        out = subprocess.check_output(
            ["git", "-C", str(repo_dir), "ls-files"],
            text=True,
            stderr=subprocess.DEVNULL,
        )
        for line in out.splitlines():
            p = line.strip().replace("\\", "/")
            if p:
                rel_paths.add(p)
    except (OSError, subprocess.CalledProcessError):
        for root, dirs, files in os.walk(repo_dir):
            dirs[:] = [d for d in dirs if d not in _SKIP_WALK_DIRS]
            root_path = Path(root)
            for name in files:
                rel_paths.add((root_path / name).relative_to(repo_dir).as_posix())
    basenames = {p.rsplit("/", 1)[-1] for p in rel_paths}
    return rel_paths, basenames


def _find_missing_repo_paths(text: str, repo_dir: Path) -> list[str]:
    if not repo_dir.is_dir():
        raise ValueError(f"--repo-dir does not exist or is not a directory: {repo_dir}")
    stripped = re.sub(r"```.*?```", "", text, flags=re.DOTALL)
    candidates: list[str] = []
    seen: set[str] = set()
    for m in _CODE_SPAN_RE.finditer(stripped):
        raw = m.group(1).strip()
        if not raw or any(ch in raw for ch in (" ", "*", "<", ">", "{", "}", "...")):
            continue
        cleaned = _LINE_SUFFIX_RE.sub("", raw).replace("\\", "/").lstrip("./")
        if _CODE_PATH_RE.match(cleaned) and cleaned not in seen:
            seen.add(cleaned)
            candidates.append(cleaned)
    if not candidates:
        return []
    rel_paths, basenames = _collect_repo_files(repo_dir)
    missing: list[str] = []
    for cand in candidates:
        if "/" in cand:
            if cand not in rel_paths and not (repo_dir / cand).is_file():
                missing.append(cand)
        elif cand not in basenames:
            missing.append(cand)
    return missing


def validate_body(
    text: str,
    allow_item_hashes: bool = False,
    repo_dir: Path | None = None,
    event: str | None = None,
) -> None:
    if not text or not text.strip():
        raise ValueError("Refusing to post empty body")
    bad = []
    if text.startswith("\ufeff"):
        bad.append("pos 0: UTF-8 BOM (U+FEFF)")
    lines = text.replace("\r\n", "\n").split("\n")
    in_fence = False
    for lineno, line in enumerate(lines, 1):
        for col, ch in enumerate(line, 1):
            o = ord(ch)
            if ch == "\ufffd":
                bad.append(f"line {lineno}:{col}: U+FFFD replacement char")
            elif (o < 0x20 and ch != "\t") or o == 0x7F:
                snippet = repr(line[max(0, col - 13):min(len(line), col + 12)])
                bad.append(f"line {lineno}:{col}: control char 0x{o:02x} near {snippet}")
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if not in_fence:
            if re.match(r"^#{1,6}\s+.*non-?blocking", line, flags=re.IGNORECASE):
                bad.append(f"line {lineno}: 'Non-blocking' heading forbidden — use 'Required Changes' or 'Optional'")
            if event == "APPROVE" and re.match(
                r"^#{1,6}\s+.*\b(optional|adjacent|required|blocking|follow-?up|changes\s+requested)\b",
                line,
                flags=re.IGNORECASE,
            ):
                bad.append(
                    f"line {lineno}: APPROVE review cannot contain Optional/Required/Follow-up finding sections"
                    " — use REQUEST_CHANGES + BLOCKED with explicit include/defer choice, or drop untriggerable nits"
                )
            cleaned = re.sub(r"``[^`]*``", "", line)
            if cleaned.count("`") % 2 != 0:
                bad.append(f"line {lineno}: unbalanced backtick count ({line.count('`')})")
    if in_fence:
        bad.append("unclosed ``` fenced code block")
    if not allow_item_hashes:
        # Strip fenced code blocks and inline code spans before checking for accidental GitHub auto-links.
        stripped = re.sub(r"```.*?```", "", text, flags=re.DOTALL)
        stripped = re.sub(r"`[^`\n]+`", "", stripped)
        for m in _ITEM_HASH_RE.finditer(stripped):
            bad.append(f"accidental GitHub auto-link '{m.group(0)}' (use 'item N' instead of '#N')")
    if repo_dir is not None:
        for missing in _find_missing_repo_paths(text, repo_dir):
            bad.append(f"cited path does not exist in {repo_dir}: `{missing}`")
    if bad:
        raise ValueError("Refusing to post mangled body:\n  " + "\n  ".join(bad[:10]))


def self_test() -> int:
    validate_body("Clean `code` and `List<T>`.\n\n```text\n0x01c7\n```\n")
    for label, sample in [
        ("NUL", "bad \x00 nul"),
        ("BEL", "bad \x07wait"),
        ("BS", "bad \x08ba9171194"),
        ("VT", "bad \x0bar gameArea"),
        ("FF", "bad \x0cform"),
        ("DEL", "bad \x7fdel"),
        ("FFFD", "bad \ufffd replacement"),
        ("BOM", "\ufeffhello"),
        ("unbalanced", "missing `close"),
        ("fence", "```text\nunclosed"),
        ("autolink", "See Item #3 for details"),
        ("nonblocking", "### Non-blocking Note\n- foo"),
    ]:
        try:
            validate_body(sample)
        except ValueError:
            pass
        else:
            raise AssertionError(f"self-test expected rejection for {label}")
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        (repo / "src" / "Waypoint").mkdir(parents=True)
        (repo / "src" / "Waypoint" / "ModsGate.cs").write_text("// ok\n", encoding="utf-8")
        (repo / "src" / "Waypoint" / "SettingsTab.xaml.cs").write_text("// ok\n", encoding="utf-8")
        validate_body(
            "Fixed `src/Waypoint/ModsGate.cs:13` and `SettingsTab.xaml.cs:42-45`.\n"
            "Ignored `src/.../*.cs` and fenced block:\n```\n`NativeMods.cs`\n```\n",
            repo_dir=repo,
        )
        for bad_cite in [
            "Touched `src/Waypoint/Views/SettingsTab.xaml.cs`.",
            "Updated `NativeMods.cs` and `ModsGateMigration.cs`.",
        ]:
            try:
                validate_body(bad_cite, repo_dir=repo)
            except ValueError as exc:
                assert "does not exist" in str(exc), f"unexpected error: {exc}"
            else:
                raise AssertionError(f"self-test expected missing-path rejection for {bad_cite}")
    validate_body("### Optional / Adjacent\n- item\n", event="REQUEST_CHANGES")
    for label, sample in [
        ("approve-optional", "### Optional\n- item"),
        ("approve-adjacent", "#### Optional / Adjacent Issues Found\n- item"),
        ("approve-required", "### Required Changes\n- item"),
        ("approve-followup", "#### Follow-up\n- item"),
    ]:
        try:
            validate_body(sample, event="APPROVE")
        except ValueError:
            pass
        else:
            raise AssertionError(f"self-test expected APPROVE rejection for {label}")
    print("post-review self-test: PASS")
    return 0


def gh_request(method: str, url: str, token: str, payload: dict | None = None) -> dict:
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--self-test", action="store_true", help="Run built-in validator self-tests and exit")
    ap.add_argument("--repo")
    ap.add_argument("--pr", type=int)
    ap.add_argument("--body-file")
    ap.add_argument("--event", choices=["APPROVE", "REQUEST_CHANGES", "COMMENT"])
    ap.add_argument("--commit-id")
    ap.add_argument("--review-id", type=int, help="Update an existing review body instead of creating a new review")
    ap.add_argument("--comment", action="store_true", help="Post an issue/PR comment instead of a review")
    ap.add_argument("--comment-id", type=int, help="Update an existing issue/PR comment body via PATCH")
    ap.add_argument("--allow-item-hashes", action="store_true", help="Allow 'Item #N' style references that GitHub auto-links")
    ap.add_argument("--allow-issue-link", type=int, action="append", default=[], help="Allow specific auto-linked #N references in GitHub /markdown preview (repeatable)")
    ap.add_argument("--repo-dir", help="Local checkout directory; reject backticked *.cs/*.xaml.cs/*.axaml.cs paths missing from it")
    args = ap.parse_args()

    if args.self_test:
        return self_test()
    if not args.repo or not args.body_file:
        ap.error("--repo and --body-file are required")
    if not args.comment_id and not args.pr:
        ap.error("--pr is required unless --comment-id is set")
    if (args.comment or args.comment_id) and (args.review_id or args.event or args.commit_id):
        ap.error("--comment/--comment-id cannot be combined with --review-id, --event, or --commit-id")
    if args.comment and args.comment_id:
        ap.error("--comment and --comment-id are mutually exclusive")

    repo_dir = Path(args.repo_dir) if args.repo_dir else None
    body = Path(args.body_file).read_text(encoding="utf-8")
    validate_body(body, allow_item_hashes=args.allow_item_hashes, repo_dir=repo_dir, event=args.event)
    check_markdown(body, args.repo, allow_issue_links=set(args.allow_issue_link))
    token = subprocess.check_output(["gh", "auth", "token"], text=True).strip()

    if args.comment_id:
        url = f"https://api.github.com/repos/{args.repo}/issues/comments/{args.comment_id}"
        resp = gh_request("PATCH", url, token, {"body": body})
        check = gh_request("GET", url, token)
    elif args.comment:
        url = f"https://api.github.com/repos/{args.repo}/issues/{args.pr}/comments"
        resp = gh_request("POST", url, token, {"body": body})
        check = gh_request("GET", f"https://api.github.com/repos/{args.repo}/issues/comments/{resp['id']}", token)
    elif args.review_id:
        url = f"https://api.github.com/repos/{args.repo}/pulls/{args.pr}/reviews/{args.review_id}"
        resp = gh_request("PUT", url, token, {"body": body})
        check = gh_request("GET", url, token)
    else:
        if not args.event or not args.commit_id:
            ap.error("--event and --commit-id are required when creating a new review")
        pr = gh_request("GET", f"https://api.github.com/repos/{args.repo}/pulls/{args.pr}", token)
        if pr["state"] != "open":
            raise RuntimeError(f"PR #{args.pr} is {pr['state']}, not open")
        if pr["head"]["sha"] != args.commit_id:
            raise RuntimeError(f"PR head moved: expected {args.commit_id}, got {pr['head']['sha']}")
        url = f"https://api.github.com/repos/{args.repo}/pulls/{args.pr}/reviews"
        resp = gh_request("POST", url, token, {
            "commit_id": args.commit_id,
            "event": args.event,
            "body": body,
        })
        check = gh_request("GET", f"{url}/{resp['id']}", token)

    returned = check.get("body") or ""
    validate_body(returned, allow_item_hashes=args.allow_item_hashes)
    if returned.replace("\r\n", "\n") != body.replace("\r\n", "\n"):
        raise RuntimeError("Posted body mismatch after read-back!")
    if args.comment or args.comment_id:
        print(f"OK {resp['html_url']} len={len(returned)}")
    else:
        print(f"OK {resp['html_url']} state={resp['state']} len={len(returned)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
