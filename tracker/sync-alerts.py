"""Report upstream overlaps without rereading every commit for every branch."""
from concurrent.futures import ThreadPoolExecutor
import re
import subprocess
import sys


def git(*args):
    return subprocess.check_output(["git", *args], encoding="utf-8", errors="replace")


def changes(span):
    # NUL cannot occur in Git paths or ordinary commit messages. Like diff-tree,
    # leave merges without a file list, but still check their issue references.
    log = git("log", "--reverse", "--no-renames", "--no-diff-merges",
              "--format=%x00%h %s (%an)%x00%B%x00", "--name-only", span)
    fields = log.split("\0")[1:]
    assert len(fields) % 3 == 0
    for i in range(0, len(fields), 3):
        subject, body, paths = fields[i:i+3]
        yield subject, set(re.findall(r"#(\d+)\b", body)), [
            p for p in paths.splitlines() if p]


def main(last, upstream):
    commits = list(changes(f"{last}..{upstream}"))
    trees = {}
    for line in git("worktree", "list", "--porcelain").splitlines():
        if line.startswith("worktree "):
            path = line[9:]
        elif line.startswith("branch refs/heads/"):
            trees[line[18:]] = path

    def scan(branch):
        paths = git("diff", "--name-only", f"{upstream}...refs/heads/{branch}").splitlines()
        if branch in trees:
            path = trees[branch]
            paths.extend(git("-C", path, "diff", "--name-only", "HEAD").splitlines())
            paths.extend(git("-C", path, "ls-files", "--others", "--exclude-standard").splitlines())
        mine = {p.lower() for p in paths}
        issue = re.match(r"^\w+/(\d+)-", branch)
        alerts = []
        for subject, issues, files in commits:
            overlap = [p for p in files if p.lower() in mine]
            why = ["touches " + ", ".join(overlap)] if overlap else []
            if issue and issue[1] in issues:
                why.append("mentions #" + issue[1])
            if why:
                alerts.append(f"ALERT branch {branch}: upstream {subject} {'; '.join(why)}")
        return alerts

    branches = git("for-each-ref", "--format=%(refname:lstrip=2)", "refs/heads").splitlines()
    with ThreadPoolExecutor(6) as pool:
        for lines in pool.map(scan, (b for b in branches if b != "main")):
            for line in lines:
                print(line)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main(*sys.argv[1:])
