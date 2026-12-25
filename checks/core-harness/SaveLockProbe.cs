using GameServer.Storage;

namespace CoreHarnessKit;

public sealed record SaveLockViolation(string Kind, string Detail);

/// <summary>
/// Instruments <see cref="Saves.Atomically(Action)"/> (and optionally <see cref="SaveDatabase"/> hooks)
/// to assert that no <see cref="GameEvents"/> dispatch or re-entrant gate acquisition happens inside a save transaction.
/// </summary>
public sealed class SaveLockProbe : IDisposable
{
    static readonly AsyncLocal<SaveLockProbe?> CurrentProbe = new();

    readonly object _sync = new();
    readonly List<SaveLockViolation> _violations = [];
    readonly HashSet<string> _heldGates = new(StringComparer.Ordinal);
    readonly SaveDatabase? _db;
    readonly Action<SaveDatabase, bool>? _prevBeforeCommit;
    readonly Action<SaveDatabase>? _prevAfterAtomic;
    int _atomicDepth;
    int _disposed;

    public SaveLockProbe(bool throwOnViolation = true, SaveDatabase? database = null)
    {
        ThrowOnViolation = throwOnViolation;
        _db = database;
        if (_db is not null)
        {
            _prevBeforeCommit = _db.BeforeCommit;
            _prevAfterAtomic = _db.AfterAtomic;
            _db.BeforeCommit = OnBeforeCommit;
            _db.AfterAtomic = OnAfterAtomic;
        }
    }

    public bool ThrowOnViolation { get; set; }

    public bool InSaveTransaction => Volatile.Read(ref _atomicDepth) > 0 || (_db?.InAtomic ?? false);

    public IReadOnlyList<SaveLockViolation> Violations
    {
        get
        {
            lock (_sync) return _violations.ToArray();
        }
    }

    public static SaveLockProbe? Active => CurrentProbe.Value;

    public void RunAtomically(Action work)
    {
        ArgumentNullException.ThrowIfNull(work);
        RunAtomically(() => { work(); return 0; });
    }

    public T RunAtomically<T>(Func<T> work)
    {
        ArgumentNullException.ThrowIfNull(work);
        var prev = CurrentProbe.Value;
        CurrentProbe.Value = this;
        Interlocked.Increment(ref _atomicDepth);
        try
        {
            if (_db is not null)
                return _db.Atomically(work);
            if (Saves.IsOpen)
                return Saves.Atomically(work);
            return work();
        }
        finally
        {
            Interlocked.Decrement(ref _atomicDepth);
            CurrentProbe.Value = prev;
        }
    }

    public void RecordGameEvent(string eventName)
    {
        if (InSaveTransaction)
            Report("GameEventInSave", $"GameEvents.{eventName} invoked inside save transaction.");
    }

    public void AssertNotInSaveTransaction(string operation)
    {
        if (InSaveTransaction)
            Report("ForbiddenInSave", $"{operation} called inside save transaction.");
    }

    /// <summary>
    /// Tracks a named gate acquisition. Flags an adversarial violation if acquired while inside a save transaction
    /// or re-entrantly while the same gate is already held on this probe.
    /// </summary>
    public IDisposable EnterGate(string gateName)
    {
        ArgumentException.ThrowIfNullOrWhiteSpace(gateName);
        if (InSaveTransaction)
            Report("GateInSave", $"Gate '{gateName}' acquired inside save transaction.");
        lock (_sync)
        {
            if (!_heldGates.Add(gateName))
                Report("ReentrantGate", $"Gate '{gateName}' acquired re-entrantly.");
        }
        return new GateScope(this, gateName);
    }

    public async Task<IDisposable> AcquireGateAsync(string gateName, SemaphoreSlim gate, CancellationToken cancellationToken = default)
    {
        ArgumentException.ThrowIfNullOrWhiteSpace(gateName);
        ArgumentNullException.ThrowIfNull(gate);
        if (InSaveTransaction)
            Report("GateInSave", $"SemaphoreSlim '{gateName}' acquired inside save transaction.");
        lock (_sync)
        {
            if (!_heldGates.Add(gateName))
                Report("ReentrantGate", $"SemaphoreSlim '{gateName}' acquired re-entrantly.");
        }
        bool acquired = false;
        try
        {
            await gate.WaitAsync(cancellationToken).ConfigureAwait(false);
            acquired = true;
            return new GateScope(this, gateName, gate);
        }
        finally
        {
            if (!acquired)
            {
                lock (_sync) _heldGates.Remove(gateName);
            }
        }
    }

    public void AssertNoViolations()
    {
        var snapshot = Violations;
        if (snapshot.Count == 0) return;
        string detail = string.Join("; ", snapshot.Select(v => $"{v.Kind}: {v.Detail}"));
        throw new InvalidOperationException($"SaveLockProbe detected {snapshot.Count} violation(s): {detail}");
    }

    public void ClearViolations()
    {
        lock (_sync) _violations.Clear();
    }

    void Report(string kind, string detail)
    {
        var violation = new SaveLockViolation(kind, detail);
        lock (_sync) _violations.Add(violation);
        if (ThrowOnViolation)
            throw new InvalidOperationException($"SaveLockProbe violation [{kind}]: {detail}");
    }

    void OnBeforeCommit(SaveDatabase db, bool hasWrites) =>
        _prevBeforeCommit?.Invoke(db, hasWrites);

    void OnAfterAtomic(SaveDatabase db) =>
        _prevAfterAtomic?.Invoke(db);

    public void Dispose()
    {
        if (Interlocked.Exchange(ref _disposed, 1) != 0) return;
        if (_db is not null)
        {
            _db.BeforeCommit = _prevBeforeCommit;
            _db.AfterAtomic = _prevAfterAtomic;
        }
    }

    sealed class GateScope(SaveLockProbe probe, string gateName, SemaphoreSlim? semaphore = null) : IDisposable
    {
        int _disposed;
        public void Dispose()
        {
            if (Interlocked.Exchange(ref _disposed, 1) != 0) return;
            semaphore?.Release();
            lock (probe._sync) probe._heldGates.Remove(gateName);
        }
    }
}
