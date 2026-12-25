using CoreHarnessKit;
using GameServer.Storage;

namespace CoreHarnessKit.SelfTests;

internal static class SelfTestsMain
{
    public static async Task<int> Main()
    {
        var runner = new HarnessRunner("CoreHarnessKit.SelfTests");

// 1. HarnessRunner checks
runner.Check("HarnessRunner records pass/fail and exit code on inner runner", () =>
{
    using var outBuf = new StringWriter();
    using var errBuf = new StringWriter();
    var inner = new HarnessRunner("inner", failFast: false, output: outBuf, error: errBuf);
    inner.Check("ok-bool", true);
    inner.Check("ok-action", () => { });
    inner.Check("bad-bool", false, "expected failure");
    inner.Check("bad-action", () => throw new InvalidOperationException("boom"));
    HarnessRunner.Assert(inner.Passed == 2, $"expected 2 passed, got {inner.Passed}");
    HarnessRunner.Assert(inner.Failed == 2, $"expected 2 failed, got {inner.Failed}");
    HarnessRunner.Assert(inner.RunAndExitCode() == 1, "expected exit code 1");
});

// 2. FaultingWorldOutput checks
await runner.CheckAsync("FaultingWorldOutput captures packets, counts sends, and resets", async () =>
{
    var output = new FaultingWorldOutput();
    bool sent = await output.SendAsync([0x01, 0x63, 0x09], "timer");
    bool dropped = await output.SendAsync([0x00, 0x18], "dropped", still: () => false);
    HarnessRunner.Assert(sent && !dropped, "expected first send true, gated send false");
    HarnessRunner.Assert(output.SendCount == 1, $"expected SendCount == 1, got {output.SendCount}");
    HarnessRunner.Assert(output.SentPackets.Count == 1, "expected 1 captured packet");
    HarnessRunner.Assert(output.SentPackets[0].Sequence == 1, "expected sequence 1");
    HarnessRunner.Assert(output.SentPackets[0].Log == "timer", "expected log preserved");

    output.Reset();
    HarnessRunner.Assert(output.SendCount == 0 && output.SentPackets.Count == 0, "Reset must clear state");
});

await runner.CheckAsync("FaultingWorldOutput injects half-open socket failures without closing peer", async () =>
{
    using var fixture = CoopAreaFixture.CreateSolo();
    var peer = fixture.PeerA;
    var kinds = new[]
    {
        OutputFaultKind.IOException,
        OutputFaultKind.SocketException,
        OutputFaultKind.ObjectDisposedException,
    };

    foreach (var kind in kinds)
    {
        peer.InjectNextFailure(kind);
        Exception? caught = null;
        try { await peer.Output.SendAsync([0x01, 0x02]); }
        catch (Exception ex) { caught = ex; }

        HarnessRunner.Assert(caught is not null, $"expected {kind} to throw");
        HarnessRunner.Assert(!FaultingWorldOutput.OutputEnded(peer.Player), "half-open failure must leave OutputEnded false");
        HarnessRunner.Assert(FaultingWorldOutput.IsOutputFailure(peer.Player, caught!),
            $"{kind} must satisfy IsOutputFailure even when half-open");
    }

    // OperationCanceledException is NOT an output failure while OutputEnded is false.
    peer.InjectNextFailure(OutputFaultKind.OperationCanceledException);
    Exception? halfOpenCancel = null;
    try { await peer.Output.SendAsync([0x01, 0x03]); }
    catch (Exception ex) { halfOpenCancel = ex; }
    HarnessRunner.Assert(halfOpenCancel is OperationCanceledException, "expected OperationCanceledException");
    HarnessRunner.Assert(!FaultingWorldOutput.IsOutputFailure(peer.Player, halfOpenCancel!),
        "OperationCanceledException must not match IsOutputFailure when OutputEnded is false");

    // OperationCanceledException IS an output failure when LeavingArea is toggled.
    peer.InjectNextFailure(OutputFaultKind.OperationCanceledException, setLeavingArea: true);
    Exception? leavingCancel = null;
    try { await peer.Output.SendAsync([0x01, 0x04]); }
    catch (Exception ex) { leavingCancel = ex; }
    HarnessRunner.Assert(leavingCancel is OperationCanceledException && peer.Player.LeavingArea,
        "expected LeavingArea toggled on cancel");
    HarnessRunner.Assert(FaultingWorldOutput.IsOutputFailure(peer.Player, leavingCancel!),
        "OperationCanceledException must match IsOutputFailure when LeavingArea is true");
});

await runner.CheckAsync("FaultingWorldOutput toggles Closed on injected failure when requested", async () =>
{
    using var fixture = CoopAreaFixture.CreateSolo();
    var peer = fixture.PeerA;
    peer.InjectNextFailure(OutputFaultKind.IOException, closePlayer: true);
    Exception? caught = null;
    try { await peer.Output.SendAsync([0x01, 0x05]); }
    catch (Exception ex) { caught = ex; }
    HarnessRunner.Assert(caught is IOException && peer.Player.Closed && peer.Player.Connection.WorldOutput.Closed,
        "closePlayer must close both Player and WorldOutput");
});

// 3. FakePeer & Program.Send integration
await runner.CheckAsync("FakePeer hooks Program.Outgoing and blocks SendGate deterministically", async () =>
{
    using var fixture = CoopAreaFixture.CreateSolo(hookOutgoing: true);
    var peer = fixture.PeerA;
    Task sendTask;
    using (await peer.BlockSendGateAsync())
    {
        sendTask = Program.Send(peer.Player, [0x01, 0x63, 0x09, 0x00, 0x00, 0x00, 0x05], "ultimatum-timer");
        HarnessRunner.Assert(!sendTask.IsCompleted, "Program.Send must wait behind blocked SendGate");
    }
    await sendTask;
    HarnessRunner.Assert(peer.SendCount == 1, $"expected 1 captured Program.Send packet, got {peer.SendCount}");
    HarnessRunner.Assert(peer.SentPackets[0].Bytes.Length == 7, "expected 7-byte captured packet");
});

// 4. CoopAreaFixture checks
runner.Check("CoopAreaFixture isolates PeerA transition/close from PeerB", () =>
{
    using var fixture = CoopAreaFixture.CreateCoop(areaId: "coop_test", areaHash: 42);
    long epoch0 = fixture.CurrentEpoch;
    var origArea = fixture.Area;

    HarnessRunner.Assert(fixture.Instance.PlayersSnapshot.Length == 2, "expected 2 players in instance");
    HarnessRunner.Assert(fixture.SameOpenArea(fixture.PeerA, origArea, epoch0), "PeerA should be open");
    HarnessRunner.Assert(fixture.SameOpenArea(fixture.PeerB!, origArea, epoch0), "PeerB should be open");

    var secondInstance = fixture.CreateSecondInstance();
    long epoch1 = fixture.BeginAreaTransition(fixture.PeerA, destination: secondInstance, setLeavingArea: true);
    HarnessRunner.Assert(epoch1 > epoch0, "BeginAreaTransition must bump epoch");
    HarnessRunner.Assert(!fixture.SameOpenArea(fixture.PeerA, origArea, epoch0), "PeerA must fail old SameOpenArea");
    HarnessRunner.Assert(ReferenceEquals(fixture.PeerA.Player.Instance, secondInstance), "PeerA must be in second instance");
    HarnessRunner.Assert(!ReferenceEquals(fixture.PeerA.Player.Area, origArea), "PeerA.Area must point to second instance");
    HarnessRunner.Assert(ReferenceEquals(fixture.PeerB!.Player.Instance, fixture.Instance), "PeerB must remain in original instance");
    HarnessRunner.Assert(ReferenceEquals(fixture.PeerB.Player.Area, origArea), "PeerB.Area must remain original area");
    HarnessRunner.Assert(fixture.SameOpenArea(fixture.PeerB, origArea, epoch1), "PeerB remains open at current epoch");

    fixture.ClosePeer(fixture.PeerB);
    HarnessRunner.Assert(!fixture.SameOpenArea(fixture.PeerB, origArea, epoch1), "closed PeerB must fail SameOpenArea");
});

// 5. SaveLockProbe checks
runner.Check("SaveLockProbe detects GameEvents and re-entrant gate inside save transaction", () =>
{
    using var probe = new SaveLockProbe(throwOnViolation: false);

    // Clean outside save tx
    using (probe.EnterGate("outer"))
        probe.RecordGameEvent("AreaTick");
    probe.AssertNoViolations();

    // Violations inside save tx
    probe.RunAtomically(() =>
    {
        probe.RecordGameEvent("MonsterKilled");
        using (probe.EnterGate("RosterGate"))
        {
            using (probe.EnterGate("RosterGate")) { }
        }
    });

    HarnessRunner.Assert(probe.Violations.Count == 4, $"expected 4 violations, got {probe.Violations.Count}");
    HarnessRunner.Assert(probe.Violations[0].Kind == "GameEventInSave", "expected GameEventInSave");
    HarnessRunner.Assert(probe.Violations[1].Kind == "GateInSave", "expected GateInSave");
    HarnessRunner.Assert(probe.Violations[2].Kind == "GateInSave", "expected nested GateInSave");
    HarnessRunner.Assert(probe.Violations[3].Kind == "ReentrantGate", "expected ReentrantGate");
});

runner.Check("SaveLockProbe throws on violation when ThrowOnViolation is true", () =>
{
    using var probe = new SaveLockProbe(throwOnViolation: true);
    bool threw = false;
    try
    {
        probe.RunAtomically(() => probe.RecordGameEvent("PlayerLeaving"));
    }
    catch (InvalidOperationException ex) when (ex.Message.Contains("GameEventInSave", StringComparison.Ordinal))
    {
        threw = true;
    }
    HarnessRunner.Assert(threw, "expected SaveLockProbe to throw on violation");
});

runner.Check("SaveLockProbe wraps SaveDatabase.Atomically and restores hooks on dispose", () =>
{
    string tempDbPath = Path.Combine(Path.GetTempPath(), $"core-harness-probe-{Guid.NewGuid():N}.db");
    string? prevSqlDir = Environment.GetEnvironmentVariable("Game_SQL_DIR");
    string defaultSqlDir = Path.GetFullPath(Path.Combine(AppContext.BaseDirectory, @"..\..\..\..\..\..\..\server\sql"));
    if (string.IsNullOrEmpty(prevSqlDir) && Directory.Exists(defaultSqlDir))
        Environment.SetEnvironmentVariable("Game_SQL_DIR", defaultSqlDir);
    try
    {
        using var db = new SaveDatabase(tempDbPath);
        int origBeforeCalls = 0;
        int origAfterCalls = 0;
        Action<SaveDatabase, bool> origBefore = (_, _) => origBeforeCalls++;
        Action<SaveDatabase> origAfter = _ => origAfterCalls++;
        db.BeforeCommit = origBefore;
        db.AfterAtomic = origAfter;

        using (var probe = new SaveLockProbe(throwOnViolation: true, database: db))
        {
            int result = probe.RunAtomically(() =>
            {
                HarnessRunner.Assert(db.InAtomic, "expected real SaveDatabase transaction");
                HarnessRunner.Assert(probe.InSaveTransaction, "expected probe to see active save transaction");
                return 42;
            });
            HarnessRunner.Assert(result == 42, "expected return value 42");
            HarnessRunner.Assert(origBeforeCalls == 1 && origAfterCalls == 1,
                $"expected preserved hooks to run once each, got before={origBeforeCalls}, after={origAfterCalls}");
            probe.AssertNoViolations();
        }

        HarnessRunner.Assert(ReferenceEquals(db.BeforeCommit, origBefore), "BeforeCommit must be restored on dispose");
        HarnessRunner.Assert(ReferenceEquals(db.AfterAtomic, origAfter), "AfterAtomic must be restored on dispose");
    }
    finally
    {
        Environment.SetEnvironmentVariable("Game_SQL_DIR", prevSqlDir);
        foreach (string suffix in new[] { "", "-wal", "-shm" })
        {
            string f = tempDbPath + suffix;
            if (File.Exists(f)) File.Delete(f);
        }
        string authPath = SaveDatabase.AuthPathFor(tempDbPath);
        foreach (string suffix in new[] { "", "-wal", "-shm" })
        {
            string f = authPath + suffix;
            if (File.Exists(f)) File.Delete(f);
        }
    }
});

        return runner.RunAndExitCode();
    }
}
