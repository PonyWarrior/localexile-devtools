import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hardening_warn


class HardeningWarnLockBodiesTests(unittest.TestCase):
    def test_single_line_lock_terminates_on_same_line(self) -> None:
        lines = [
            "void M()",
            "{",
            "    lock (gate) count++;",
            "    await SendAsync();",
            "}",
        ]
        spans = hardening_warn.lock_bodies(lines)
        self.assertEqual(spans, [(2, 2)])
        hits = hardening_warn.scan(
            {"Modules/Core/Foo.cs": [(4, lines[3])]},
            lambda _path: lines,
        )
        self.assertEqual([h for h in hits if h.startswith("H8 ")], [])

    def test_block_lock_still_flags_await_inside(self) -> None:
        lines = [
            "void M()",
            "{",
            "    lock (gate)",
            "    {",
            "        await SendAsync();",
            "    }",
            "}",
        ]
        spans = hardening_warn.lock_bodies(lines)
        self.assertEqual(spans, [(2, 5)])
        hits = hardening_warn.scan(
            {"Modules/Core/Foo.cs": [(5, lines[4])]},
            lambda _path: lines,
        )
        self.assertEqual(len([h for h in hits if h.startswith("H8 ")]), 1)

    def test_dispose_off_frame_monsters_and_task_run_flagged(self) -> None:
        lines = [
            "sealed class UnloadCleanup : IDisposable",
            "{",
            "    public void Dispose()",
            "    {",
            "        if (area.Monsters.TryGetValue(id, out var boss))",
            "            boss.DamageImmune = false;",
            "        _ = Task.Run(() => ClearAsync());",
            "    }",
            "}",
        ]
        hits = hardening_warn.scan(
            {"Modules/Core/Game/World/MapInfluence.cs": [(5, lines[4]), (7, lines[6])]},
            lambda _path: lines,
        )
        self.assertEqual(len([h for h in hits if h.startswith("H8 ") and ".Monsters" in h]), 1)
        self.assertEqual(len([h for h in hits if h.startswith("H3 ") and "Task.Run" in h]), 1)

    def test_dispose_deferred_monsters_not_flagged(self) -> None:
        lines = [
            "sealed class UnloadCleanup : IDisposable",
            "{",
            "    public void Dispose()",
            "    {",
            "        area.Defer(() => {",
            "            if (area.Monsters.TryGetValue(id, out var boss))",
            "                boss.DamageImmune = false;",
            "        });",
            "    }",
            "}",
        ]
        hits = hardening_warn.scan(
            {"Modules/Core/Game/World/MapInfluence.cs": [(6, lines[5])]},
            lambda _path: lines,
        )
        self.assertEqual([h for h in hits if h.startswith("H8 ")], [])

    def test_cts_dispose_in_teardown_flagged_when_token_used(self) -> None:
        lines = [
            "class Win {",
            "    private CancellationTokenSource? _closeCts;",
            "    void Work() { var tok = _closeCts.Token; }",
            "    public void Closed() {",
            "        _closeCts?.Dispose();",
            "    }",
            "}",
        ]
        hits = hardening_warn.scan({"src/Win.cs": [(5, lines[4])]}, lambda _: lines)
        self.assertEqual(len([h for h in hits if h.startswith("H3 ") and "CTS.Dispose()" in h]), 1)

    def test_path_trim_end_and_is_path_rooted_and_all_directories(self) -> None:
        lines = [
            "class Fs {",
            "    string Norm(string p) => p.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);",
            "    bool Abs(string p) => Path.IsPathRooted(p);",
            "    void Walk(string d) { Directory.EnumerateFiles(d, \"*\", SearchOption.AllDirectories); }",
            "}",
        ]
        hits = hardening_warn.scan(
            {"src/Fs.cs": [(2, lines[1]), (3, lines[2]), (4, lines[3])]},
            lambda _: lines,
        )
        self.assertEqual(len([h for h in hits if h.startswith("H10 ") and "TrimEnd" in h]), 1)
        self.assertEqual(len([h for h in hits if h.startswith("H10 ") and "IsPathRooted" in h]), 1)
        self.assertEqual(len([h for h in hits if h.startswith("H2 ") and "AllDirectories" in h]), 1)

    def test_fileinfo_length_readallbytes_toctou(self) -> None:
        lines = [
            "class Store {",
            "    byte[] Load(string p) {",
            "        if (new FileInfo(p).Length > 1024) throw new InvalidDataException();",
            "        return File.ReadAllBytes(p);",
            "    }",
            "}",
        ]
        hits = hardening_warn.scan({"src/Store.cs": [(4, lines[3])]}, lambda _: lines)
        self.assertEqual(len([h for h in hits if h.startswith("H2 ") and "TOCTOU" in h]), 1)

    def test_posix_open_missing_o_nonblock_and_guarded_not_flagged(self) -> None:
        bad = [
            "int fd = ::openat(dirfd, name, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);",
        ]
        good = [
            "int fd = ::openat(dirfd, name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);",
        ]
        stream = [
            "file.open(path, O_RDONLY);",
        ]
        self.assertEqual(len(hardening_warn.scan({"src/x.cpp": [(1, bad[0])]}, lambda _: bad)), 1)
        self.assertEqual(hardening_warn.scan({"src/x.cpp": [(1, good[0])]}, lambda _: good), [])
        self.assertEqual(hardening_warn.scan({"src/x.cpp": [(1, stream[0])]}, lambda _: stream), [])

    def test_set_env_var_in_test_requires_collection(self) -> None:
        bad = [
            "public class EnvTests {",
            "    void Run() { Environment.SetEnvironmentVariable(\"LECE_LANGUAGE\", \"ru\"); }",
            "}",
        ]
        good = [
            "[Collection(\"Serial\")]",
            "public class EnvTests {",
            "    void Run() { Environment.SetEnvironmentVariable(\"LECE_LANGUAGE\", \"ru\"); }",
            "}",
        ]
        self.assertEqual(len(hardening_warn.scan({"tests/EnvTests.cs": [(2, bad[1])]}, lambda _: bad)), 1)
        self.assertEqual(hardening_warn.scan({"tests/EnvTests.cs": [(3, good[2])]}, lambda _: good), [])

    def test_surrogate_slice_and_bare_send_world(self) -> None:
        lines = [
            "class Ui {",
            "    string Clip(string s) => s[..MaxLen];",
            "    string Safe(string s) { var n = char.IsHighSurrogate(s[MaxLen - 1]) ? MaxLen - 1 : MaxLen; return s[..MaxLen]; }",
            "    async Task Pub(Player p) {",
            "        await SendWorldRecord(p, rec);",
            "        var ok = await SendWorldCreate(p, rec);",
            "        if (!await TrySendWorldRemoval(p, id)) return;",
            "    }",
            "}",
        ]
        hits = hardening_warn.scan(
            {"src/Ui.cs": [(2, lines[1]), (3, lines[2]), (5, lines[4]), (6, lines[5]), (7, lines[6])]},
            lambda _: lines,
        )
        # Line 2 has IsHighSurrogate on line 3 within window, so test Clip in isolation for positive check:
        clip_only = ["class Ui {", "    string Clip(string s) => s[..MaxLen];", "}"]
        clip_hits = hardening_warn.scan({"src/Ui.cs": [(2, clip_only[1])]}, lambda _: clip_only)
        self.assertEqual(len([h for h in clip_hits if h.startswith("H1 ") and "surrogate" in h]), 1)
        self.assertEqual([h for h in hits if h.startswith("H5 ") and ":6:" in h], [])
        self.assertEqual([h for h in hits if h.startswith("H5 ") and ":7:" in h], [])
        self.assertEqual(len([h for h in hits if h.startswith("H5 ") and ":5:" in h]), 1)


if __name__ == "__main__":
    unittest.main()
