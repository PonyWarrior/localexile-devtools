"""Write tracker/shortlist.md: open issues of [tracker] main_repo nobody is assigned to and no open PR mentions.
Run: python tracker/shortlist.py   (needs the GitHub CLI `gh`, logged in)
Claims made only in comments are not detected: read the issue's last comments before claiming."""
import json, re, subprocess, pathlib, datetime, sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import devtools_config

REPO = devtools_config.load()["tracker"]["main_repo"]
OUT = pathlib.Path(__file__).with_name("shortlist.md")


def gh(*args):
    return json.loads(subprocess.run(["gh", *args], capture_output=True, text=True, encoding="utf-8", check=True).stdout)


issues = gh("issue", "list", "-R", REPO, "--state", "open", "--limit", "500",
            "--json", "number,title,labels,assignees,comments,updatedAt")
prs = gh("pr", "list", "-R", REPO, "--state", "open", "--limit", "500",
         "--json", "number,title,body,isDraft,closingIssuesReferences")
mentioned = {}
for p in prs:
    refs = {int(n) for n in re.findall(r"#(\d+)", f"{p['title']} {p['body'] or ''}")}
    refs |= {r["number"] for r in p.get("closingIssuesReferences") or []}
    for n in refs:
        mentioned.setdefault(n, []).append(p["number"])

free, taken = [], []
for i in sorted(issues, key=lambda i: i["number"]):
    labels = [l["name"] for l in i["labels"]]
    last = i["comments"][-1] if i["comments"] else None
    row = (i["number"], i["title"].replace("|", "/"), ",".join(labels), len(i["comments"]),
           last["author"]["login"] if last else "", i["updatedAt"][:10])
    if i["assignees"] or "In progress" in labels:
        taken.append((*row, "assigned " + ",".join(a["login"] for a in i["assignees"])))
    elif i["number"] in mentioned:
        taken.append((*row, "PR " + ",".join(f"#{n}" for n in mentioned[i["number"]])))
    else:
        free.append(row)

priority = lambda r: (not any(l in r[2] for l in ("bug", "help wanted", "Open To Overtake")), -r[0])
lines = [f"# {REPO} issue shortlist ({datetime.date.today()}, {len(issues)} open issues, {len(prs)} open PRs)", "",
         "Free = no assignee, no open PR mentions it. Comment claims are NOT detected: read the last comments first.", "",
         f"## Free ({len(free)})", "", "| # | title | labels | comments | last commenter | updated |", "|---|---|---|---|---|---|"]
lines += [f"| {r[0]} | {r[1]} | {r[2]} | {r[3]} | {r[4]} | {r[5]} |" for r in sorted(free, key=priority)]
lines += ["", f"## Taken ({len(taken)})", "", "| # | title | why |", "|---|---|---|"]
lines += [f"| {r[0]} | {r[1]} | {r[6]} |" for r in taken]
OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
print(f"{OUT}: {len(free)} free, {len(taken)} taken")
