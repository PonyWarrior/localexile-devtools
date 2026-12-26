namespace CoreHarnessKit;

/// <summary>Zero-dependency check runner with pass/fail summary and exit code.</summary>
public sealed class HarnessRunner(string? suiteName = null, bool failFast = false, TextWriter? output = null, TextWriter? error = null)
{
    readonly TextWriter _out = output ?? Console.Out;
    readonly TextWriter _err = error ?? Console.Error;
    readonly bool _failFast = failFast;
    readonly string? _suiteName = suiteName;
    readonly List<string> _failures = [];

    public int Passed { get; private set; }
    public int Failed => _failures.Count;
    public IReadOnlyList<string> Failures => _failures;

    public void Check(string name, bool condition, string? detail = null)
    {
        if (condition)
        {
            Passed++;
            _out.WriteLine($"[PASS] {name}");
            return;
        }
        RecordFailure(name, detail ?? "condition was false");
    }

    public void Check(string name, Action test)
    {
        ArgumentNullException.ThrowIfNull(test);
        try
        {
            test();
            Passed++;
            _out.WriteLine($"[PASS] {name}");
        }
        catch (Exception ex)
        {
            RecordFailure(name, ex.Message);
        }
    }

    public async Task CheckAsync(string name, Func<Task> test)
    {
        ArgumentNullException.ThrowIfNull(test);
        try
        {
            await test().ConfigureAwait(false);
            Passed++;
            _out.WriteLine($"[PASS] {name}");
        }
        catch (Exception ex)
        {
            RecordFailure(name, ex.Message);
        }
    }

    public static void Assert(bool condition, string message)
    {
        if (!condition) throw new InvalidOperationException($"ASSERT FAILED: {message}");
    }

    public string Summary()
    {
        string prefix = string.IsNullOrWhiteSpace(_suiteName) ? "Summary" : $"{_suiteName} summary";
        return $"{prefix}: {Passed} passed, {Failed} failed";
    }

    public int RunAndExitCode()
    {
        _out.WriteLine(Summary());
        return Failed == 0 ? 0 : 1;
    }

    void RecordFailure(string name, string detail)
    {
        _failures.Add($"{name}: {detail}");
        _err.WriteLine($"[FAIL] {name}: {detail}");
        if (_failFast)
            throw new InvalidOperationException($"Check failed: {name} — {detail}");
    }
}
