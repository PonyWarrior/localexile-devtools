#!/usr/bin/env python3
"""Post or update a GitHub PR review from a UTF-8 body file with strict anti-mangling checks."""
import argparse
import json
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

_ITEM_HASH_RE = re.compile(r"\b(?:R\d+|Round\s+\d+|Sweep\s+\d+|Item|Finding|Point|Bug|Issue)\s+#\d{1,3}\b", re.IGNORECASE)


def validate_body(text: str, allow_item_hashes: bool = False) -> None:
    bad = []
    for i, ch in enumerate(text):
        o = ord(ch)
        if ch == "\ufffd":
            bad.append(f"pos {i}: U+FFFD replacement char")
        elif o < 0x20 and ch not in ("\n", "\r", "\t"):
            bad.append(f"pos {i}: control char 0x{o:02x}")
    if not allow_item_hashes:
        # Strip fenced code blocks and inline code spans before checking for accidental GitHub auto-links.
        stripped = re.sub(r"```.*?```", "", text, flags=re.DOTALL)
        stripped = re.sub(r"`[^`\n]+`", "", stripped)
        for m in _ITEM_HASH_RE.finditer(stripped):
            bad.append(f"accidental GitHub auto-link '{m.group(0)}' (use 'item N' instead of '#N')")
    if bad:
        raise ValueError("Refusing to post mangled body:\n  " + "\n  ".join(bad[:10]))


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
    ap.add_argument("--repo", required=True)
    ap.add_argument("--pr", type=int, required=True)
    ap.add_argument("--body-file", required=True)
    ap.add_argument("--event", choices=["APPROVE", "REQUEST_CHANGES", "COMMENT"])
    ap.add_argument("--commit-id")
    ap.add_argument("--review-id", type=int, help="Update an existing review body instead of creating a new review")
    ap.add_argument("--comment", action="store_true", help="Post an issue/PR comment instead of a review")
    ap.add_argument("--allow-item-hashes", action="store_true", help="Allow 'Item #N' style references that GitHub auto-links")
    args = ap.parse_args()

    if args.comment and (args.review_id or args.event or args.commit_id):
        ap.error("--comment cannot be combined with --review-id, --event, or --commit-id")

    body = Path(args.body_file).read_text(encoding="utf-8")
    validate_body(body, allow_item_hashes=args.allow_item_hashes)
    token = subprocess.check_output(["gh", "auth", "token"], text=True).strip()

    if args.comment:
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
        pr_url = f"https://api.github.com/repos/{args.repo}/pulls/{args.pr}"
        pr = gh_request("GET", pr_url, token)
        if pr["state"] != "open":
            raise RuntimeError(f"PR #{args.pr} is not open (state={pr['state']})")
        if pr["head"]["sha"] != args.commit_id:
            raise RuntimeError(f"Head mismatch: expected {args.commit_id}, got {pr['head']['sha']}")
        url = f"{pr_url}/reviews"
        resp = gh_request("POST", url, token, {"commit_id": args.commit_id, "event": args.event, "body": body})
        check = gh_request("GET", f"{url}/{resp['id']}", token)

    returned = check.get("body", "")
    validate_body(returned, allow_item_hashes=args.allow_item_hashes)
    if returned.replace("\r\n", "\n") != body.replace("\r\n", "\n"):
        raise RuntimeError("Posted body mismatch after read-back!")
    if args.comment:
        print(f"OK {resp['html_url']} len={len(returned)}")
    else:
        print(f"OK {resp['html_url']} state={resp['state']} len={len(returned)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
