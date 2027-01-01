"""Flag risky patterns in the lines a branch adds (maintainer-hardening categories H1-H11).

Usage: python -I checks/hardening_warn.py --repo <checkout> --base <rev> [--head HEAD]
       python -I checks/hardening_warn.py --self-test
Prints `WARN Hn path:line: <why> | <line>` per hit. Exit 2 when anything was flagged, 0 when clean, 1 on error.
Heuristics only: every hit must be answered in the review file's `## Hardening` section, not necessarily fixed.
See review/prompts/_hardening-pass.md for the H1-H11 review checklist.
"""
import argparse
import re
import subprocess
import sys

CODE = re.compile(r"\.(cs|cpp|hpp|h|c)$")
ASYNC = re.compile(r"Task\.Delay\(|\bAreaDelay\w*\(|\bSendAfter\(|\bSchedule\w*\(|\bEnqueue\w*\(.*=>")
# static fields (not methods: no parens before the name) holding delegates or collections
STATIC_STATE = re.compile(
    r"\bstatic\b[^()=]*\b(Func<|Action<|Action\s|Dictionary<|ConcurrentDictionary<|ConditionalWeakTable<|List<|"
    r"HashSet<|Queue<|event\s)[^()=]*\b\w+\s*(=|;)")
FLOAT_PARSE = re.compile(r"\b(float|double|decimal|Single|Double)\.(Try)?Parse\(")
NAN_COMPARE = re.compile(r"\b\w*(err|error|delta|diff|dist|tol|seconds|scale)\w*\s*[<>]=?\s*[\w.]+", re.I)
LOG = re.compile(r"\b(Log|Logger|ServerLog|_log|log)\.(Info|Information|Debug|Warn|Warning|Write\w*)\(|Console\.Write")
HOT_METHOD = re.compile(r"(Hit|Tick|Frame|Blast|Update|Damage|Projectile)", re.I)
UNLOAD_METHOD = re.compile(r"^(Dispose|OnUnload|CleanupOnUnload)$")
CTS_DISPOSE_METHOD = re.compile(r"^(Dispose|OnUnload|Unload|CleanupOnUnload|OnClosed|Closed|Cancel\w*)$")
CTS_DISPOSE = re.compile(r"\b\w*cts\b\s*\??\.\s*Dispose\s*\(", re.I)
CTS_USE = re.compile(r"\.(?:Token|IsCancellationRequested)\b|CreateLinkedTokenSource\s*\(")
TRIM_END_SEP = re.compile(r"\.TrimEnd\s*\([^)]*(?:DirectorySeparatorChar|AltDirectorySeparatorChar|'\\\\'|'/')")
IS_PATH_ROOTED = re.compile(r"\bPath\.IsPathRooted\s*\(")
ALL_DIRECTORIES = re.compile(r"\bSearchOption\.AllDirectories\b")
READ_ALL_BYTES = re.compile(r"\bFile\.ReadAll(?:Bytes|Text)(?:Async)?\s*\(")
FILE_INFO_REF = re.compile(r"\bFileInfo\b")
POSIX_OPEN = re.compile(r"(?:::)?\b(open|openat)\s*\(")
POSIX_OPEN_FLAGS = re.compile(r"\bO_(?:NOFOLLOW|RDONLY|WRONLY|RDWR|CREAT)\b")
SET_ENV_VAR = re.compile(r"\bEnvironment\.SetEnvironmentVariable\s*\(")
SURROGATE_SLICE = re.compile(r"\[\s*\.\.\s*(?:Max\w*|\w*(?:Max|Limit|Cap)\w*)\s*\]")
BARE_SEND_WORLD = re.compile(r"^\s*await\s+(?:[\w.]+\.)?(SendWorldRecord|SendWorldCreate|TrySendWorldRemoval)\s*\(")
MONSTER_TABLE_TOUCH = re.compile(r"\.Monsters\b")
UNLOAD_TASK_RUN = re.compile(r"\bTask\.Run\s*\(")
METHOD_DECL = re.compile(r"^\s*(?:(?:public|private|protected|internal|static|async|override|virtual|sealed|unsafe)\s+)+"
                         r"[\w<>\[\],.? ]+?\s+(\w+)\s*\(")
LOCK = re.compile(r"\block\s*\(")
SUPPRESS_FLOW = re.compile(r"\bExecutionContext\.SuppressFlow\s*\(")
UNDER_LOCK = re.compile(r"\bawait\b|\.Invoke\(|\bSend\w*\(|\bstore\(|\bEnqueue\(|\?\.Invoke|\bRaise\w*\(")
WIN32_NATIVE = re.compile(r"\b(HWND|HMODULE|GetModuleHandle\w*|VirtualQuery|VirtualProtect|__try|SetWindowsHookEx\w*|"
                          r"IMAGE_\w+|GetProcAddress|CreateWindowEx\w*)\b|#include\s*<windows\.h>")
WIN32_GUARD = re.compile(r"#\s*if(def)?\s*(defined\s*\(\s*)?_WIN32|#\s*if\s+defined\s*\(\s*_MSC_VER")
PINVOKE = re.compile(r"\[(DllImport|LibraryImport)\(")
SQL_CONCAT = re.compile(r"\|\|")
SQL_SEMI_IN_STRING = re.compile(r"'[^']*;[^']*'")


def added_lines(repo, base, head):
    """{path: [(line_no, text), ...]} for lines added between base and head."""
    out = subprocess.run(["git", "-C", repo, "diff", "--unified=0", "--no-color", f"{base}...{head}"],
                         capture_output=True, text=True, encoding="utf-8", errors="replace", check=True).stdout
    files, path, line = {}, None, 0
    for raw in out.splitlines():
        if raw.startswith("+++ "):
            path = None if raw[4:] == "/dev/null" else raw[6:]
        elif raw.startswith("@@"):
            m = re.search(r"\+(\d+)", raw)
            line = int(m.group(1)) if m else 0
        elif raw.startswith("+") and path:
            files.setdefault(path, []).append((line, raw[1:]))
            line += 1
    return files


def file_at(repo, head, path):
    r = subprocess.run(["git", "-C", repo, "show", f"{head}:{path}"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    return r.stdout.splitlines() if r.returncode == 0 else []


def enclosing_method(lines, idx):
    for i in range(idx, -1, -1):
        m = METHOD_DECL.match(lines[i])
        if m:
            return m.group(1)
    return ""


def lock_bodies(lines):
    """[(first, last)] 0-based line spans of `lock (...) { ... }` blocks (brace counting, good enough for C#)."""
    spans = []
    for i, text in enumerate(lines):
        if not LOCK.search(text):
            continue
        depth, opened = 0, False
        for j in range(i, len(lines)):
            depth += lines[j].count("{") - lines[j].count("}")
            opened = opened or "{" in lines[j]
            if opened and depth <= 0:
                spans.append((i, j))
                break
            if not opened and j >= i and lines[j].rstrip().endswith(";"):  # lock (x) single statement
                spans.append((i, j))
                break
    return spans


def scan(files, read):
    """files: {path: [(line, text)]}; read(path) -> full new file lines. Returns ['Hn path:line: why | text']."""
    hits = []

    def hit(key, path, no, why, text):
        hits.append(f"{key} {path}:{no}: {why} | {text.strip()[:140]}")

    for path, added in files.items():
        if path.startswith("sql/") and path.endswith(".sql"):
            for no, text in added:
                if SQL_CONCAT.search(text) and "COALESCE" not in text.upper():
                    hit("H11", path, no, "|| on a column that may be NULL wipes it: COALESCE(col, '')", text)
                if SQL_SEMI_IN_STRING.search(text):
                    hit("H11", path, no, "';' inside a string literal (statement splitters cut there)", text)
            continue
        if not CODE.search(path):
            continue
        is_test = "/tests/" in f"/{path}" or path.startswith("tests/")
        if is_test:
            if path.endswith(".cs"):
                full = None
                for no, text in added:
                    code = text.split("//")[0]
                    if SET_ENV_VAR.search(code):
                        full = full if full is not None else read(path)
                        if not any("[Collection(" in l for l in full):
                            hit("H11", path, no, "Environment.SetEnvironmentVariable in test without [Collection(...)]: "
                                "parallel xUnit tests will race", text)
            continue
        full = None
        native = not path.endswith(".cs")
        for no, text in added:
            code = text.split("//")[0]
            if not code.strip():
                continue
            if not native:
                if ASYNC.search(code):
                    hit("H3", path, no, "deferred work: when it runs re-check player Closed/LeavingArea/area/"
                        "instance; capture ids, not objects", text)
                if SUPPRESS_FLOW.search(code):
                    full = full if full is not None else read(path)
                    idx = no - 1
                    if not any("IsFlowSuppressed(" in l for l in full[max(0, idx - 5):idx + 2]):
                        hit("H3", path, no, "ExecutionContext.SuppressFlow() without IsFlowSuppressed() guard "
                            "throws InvalidOperationException if flow is already suppressed", text)
                if STATIC_STATE.search(code):
                    hit("H7", path, no, "static mutable state/delegate: hot reload keeps it; bound/clear it", text)
                if FLOAT_PARSE.search(code) and "Culture" not in code:
                    hit("H10", path, no, "float parse without CultureInfo.InvariantCulture", text)
                if NAN_COMPARE.search(code) and re.search(r"\bif\s*\(|\?|return", code) and "IsFinite" not in code \
                        and "IsNaN" not in code and re.search(r"\b(float|double)\b|\d\.\d|f\b", code):
                    hit("H1", path, no, "float comparison: NaN passes `x > limit`; use !float.IsFinite(x) ||", text)
                if PINVOKE.search(code):
                    full = full if full is not None else read(path)
                    if not any("OperatingSystem.Is" in l or "SupportedOSPlatform" in l for l in full):
                        hit("H10", path, no, "P/Invoke without OperatingSystem.IsWindows()/[SupportedOSPlatform]", text)
                if LOG.search(code) and "Trace" not in code:
                    full = full if full is not None else read(path)
                    name = enclosing_method(full, min(no - 1, len(full) - 1)) if full else ""
                    if HOT_METHOD.search(name):
                        hit("H11", path, no, f"log line in per-event method {name}: gate it behind a trace flag", text)
                if MONSTER_TABLE_TOUCH.search(code) and ".Defer(" not in code:
                    full = full if full is not None else read(path)
                    idx = min(no - 1, len(full) - 1) if full else -1
                    name = enclosing_method(full, idx) if idx >= 0 else ""
                    if UNLOAD_METHOD.match(name) and not any(".Defer(" in l for l in full[max(0, idx - 3):idx + 1]):
                        hit("H8", path, no, f"off-frame .Monsters access in {name}: defer onto area.Defer(...) "
                            "instead of mutating MonsterTable on ModHost._gate", text)
                if UNLOAD_TASK_RUN.search(code) and not re.search(r"\bawait\b", code):
                    full = full if full is not None else read(path)
                    idx = min(no - 1, len(full) - 1) if full else -1
                    name = enclosing_method(full, idx) if idx >= 0 else ""
                    if UNLOAD_METHOD.match(name):
                        hit("H3", path, no, f"fire-and-forget Task.Run in {name}: guard with per-instance generation "
                            "token and observe/log non-output exceptions", text)
                if CTS_DISPOSE.search(code):
                    full = full if full is not None else read(path)
                    idx = min(no - 1, len(full) - 1) if full else -1
                    name = enclosing_method(full, idx) if idx >= 0 else ""
                    if CTS_DISPOSE_METHOD.match(name) and any(CTS_USE.search(l) for l in full):
                        hit("H3", path, no, f"CTS.Dispose() in {name} races in-flight .Token/CreateLinkedTokenSource "
                            "(ObjectDisposedException); defer disposal past async uses", text)
                if TRIM_END_SEP.search(code):
                    hit("H10", path, no, "TrimEnd on directory separators turns drive root 'C:\\\\' into 'C:'; "
                        "use Path.TrimEndingDirectorySeparator", text)
                if IS_PATH_ROOTED.search(code):
                    hit("H10", path, no, "Path.IsPathRooted accepts drive-relative paths ('\\\\foo', 'C:bar'); "
                        "use Path.IsPathFullyQualified", text)
                if ALL_DIRECTORIES.search(code):
                    hit("H2", path, no, "SearchOption.AllDirectories follows symlinked subdirs; use "
                        "FileSystemEnumerable skipping ReparsePoint", text)
                if READ_ALL_BYTES.search(code):
                    full = full if full is not None else read(path)
                    idx = min(no - 1, len(full) - 1) if full else -1
                    if idx >= 0:
                        win = "\n".join(full[max(0, idx - 15):idx + 1])
                        if FILE_INFO_REF.search(win) and ".Length" in win:
                            hit("H2", path, no, "FileInfo.Length followed by File.ReadAll* is a size-check TOCTOU; "
                                "use a single bounded FileStream read", text)
                if SURROGATE_SLICE.search(code):
                    full = full if full is not None else read(path)
                    idx = min(no - 1, len(full) - 1) if full else -1
                    win = full[max(0, idx - 15):idx + 15] if idx >= 0 else []
                    if not any("IsHighSurrogate" in l for l in win):
                        hit("H1", path, no, "string range slice [..Max*] can split a UTF-16 surrogate pair; "
                            "check char.IsHighSurrogate before slicing", text)
                if BARE_SEND_WORLD.search(code):
                    hit("H5", path, no, "bare awaited SendWorldRecord/SendWorldCreate/TrySendWorldRemoval ignores "
                        "bool admission result; check return value", text)
            else:
                if WIN32_NATIVE.search(code):
                    full = full if full is not None else read(path)
                    if not any(WIN32_GUARD.search(l) for l in full):
                        hit("H10", path, no, "Win32-only API in a file with no _WIN32 guard (Linux build)", text)
                if POSIX_OPEN.search(code) and not re.search(r"(?:\.|->)\s*open\s*\(", code):
                    full = full if full is not None else read(path)
                    idx = min(no - 1, len(full) - 1) if full else -1
                    win = "\n".join(full[idx:min(len(full), idx + 3)]) if idx >= 0 else code
                    if POSIX_OPEN_FLAGS.search(win) and "O_NONBLOCK" not in win:
                        hit("H10", path, no, "POSIX open/openat without O_NONBLOCK blocks indefinitely on a FIFO "
                            "before fstat(!S_ISREG)", text)
        if not native:
            full = full if full is not None else read(path)
            added_nos = {no for no, _ in added}
            for first, last in lock_bodies(full):
                if not any(n + 1 in added_nos for n in range(first, last + 1)):
                    continue
                for n in range(first, last + 1):
                    text = full[n].split("//")[0]
                    if n == first:  # same-line body: `lock (x) { store(y); }`
                        text = text.split("{", 1)[1] if "{" in text else ""
                    if UNDER_LOCK.search(text):
                        hit("H8", path, n + 1, "await/callback/send inside lock: do it after the lock, re-validate",
                            full[n])
    return hits


def self_test():
    cs = ["class A {",
          "  static Dictionary<int, Func<int>> map = new();",
          "  public async Task OnHit(Player p) {",
          "    await Task.Delay(5);",
          "    Log.Info(\"hit\");",
          "    lock (_lock) { store(x); }",
          "    float.Parse(s);",
          "    if (err > tolerance) return 1.0f;",
          "    using (ExecutionContext.SuppressFlow()) _ = Task.Run(() => {});",
          "  }",
          "}"]
    files = {"src/A.cs": [(i + 1, t) for i, t in enumerate(cs)],
             "sql/updates/x.sql": [(1, "UPDATE t SET notes = notes || 'a;b';")],
             "src/native-shim/src/x.cpp": [(3, "HWND h = nullptr;")],
             "tests/T.cs": [(1, "await Task.Delay(1);")]}
    full = {"src/A.cs": cs, "src/native-shim/src/x.cpp": ["int a;", "", "HWND h = nullptr;"]}
    keys = sorted(h.split(" ")[0] + ":" + h.split(" ")[1].rstrip(":").rsplit(":", 1)[1] for h in scan(files, full.get))
    expect = sorted(["H7:2", "H3:4", "H11:5", "H8:6", "H10:7", "H1:8", "H3:9", "H11:1", "H11:1", "H10:3"])
    assert keys == expect, keys
    guarded = {"src/native-shim/src/y.cpp": [(2, "HWND h;")]}
    assert scan(guarded, lambda p: ["#if defined(_WIN32)", "HWND h;", "#endif"]) == []
    guarded_flow = {"src/Flow.cs": [(2, "else using (ExecutionContext.SuppressFlow()) _ = Task.Run(() => {});")]}
    assert scan(guarded_flow, lambda p: ["if (ExecutionContext.IsFlowSuppressed()) return;",
                                         "else using (ExecutionContext.SuppressFlow()) _ = Task.Run(() => {});"]) == []
    print("self-test ok")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=".")
    ap.add_argument("--base")
    ap.add_argument("--head", default="HEAD")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        self_test()
        return 0
    if not a.base:
        ap.error("--base is required")
    hits = scan(added_lines(a.repo, a.base, a.head), lambda p: file_at(a.repo, a.head, p))
    for h in hits:
        print("WARN " + h)
    print(f"{len(hits)} hardening pattern(s) in added lines; answer each in the review file's ## Hardening section"
          if hits else "no hardening patterns in added lines")
    return 2 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
