# CoreHarnessKit

Reusable adversarial test kit for Core PR scratch harnesses (Core forbids committing `tests/`).

## Helpers

- `FaultingWorldOutput` — packet sink/capture (`SendCount`, `SentPackets`), injectable half-open failures (`IOException`, `SocketException`, `ObjectDisposedException`, `OperationCanceledException`, `InvalidOperationException` with optional `closeOutput`/`setLeavingArea`/`closePlayer`), `IsOutputFailure`, `OutputEnded`, and `HookOutgoing(player)`.
- `FakePeer` — wraps a real `Player` via `Program.DriveByServer`, exposes `SendGate` / `BlockSendGateAsync()`, `SwapInstance(next)`, and close/leaving/disconnect helpers.
- `CoopAreaFixture` — builds an `InstanceState` + `GameArea` with 1 or 2 `FakePeer`s (`CreateSolo` / `CreateCoop`), epoch tracking, `SameOpenArea`, and `BeginAreaTransition`.
- `SaveLockProbe` — wraps `Saves.Atomically` / `SaveDatabase.Atomically` to assert no `GameEvents` dispatch or re-entrant gate acquisition happens inside a save transaction. Preserves and restores existing `SaveDatabase` hooks on dispose.
- `HarnessRunner` — zero-dependency `Check` / `CheckAsync` runner with pass/fail summary and exit code.

## Example PR scratch harness

`MyPrHarness.csproj`:
```xml
<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup>
    <OutputType>Exe</OutputType>
    <TargetFramework>net10.0</TargetFramework>
    <ImplicitUsings>enable</ImplicitUsings>
    <Nullable>enable</Nullable>
  </PropertyGroup>
  <ItemGroup>
    <ProjectReference Include="..\checks\core-harness\CoreHarnessKit.csproj" />
  </ItemGroup>
</Project>
```

`Program.cs` (use a named class instead of top-level statements so `Program` does not shadow `GameServer.Gateway`'s `Program`):
```csharp
using CoreHarnessKit;

namespace MyPrHarness;

internal static class HarnessMain
{
    public static async Task<int> Main()
    {
        var runner = new HarnessRunner("PR-xxxx");
        await runner.CheckAsync("PeerA half-open IOException does not break PeerB", async () =>
        {
            using var fix = CoopAreaFixture.CreateCoop();
            fix.PeerA.InjectNextFailure(OutputFaultKind.IOException);
            try { await fix.PeerA.Output.SendAsync([0x01, 0x63, 0x09]); }
            catch (IOException ex) when (FaultingWorldOutput.IsOutputFailure(fix.PeerA.Player, ex)) { }
            HarnessRunner.Assert(await fix.PeerB!.Output.SendAsync([0x01, 0x63, 0x09]), "PeerB delivery failed");
            HarnessRunner.Assert(fix.PeerB.SendCount == 1, "expected 1 packet on PeerB");
        });
        return runner.RunAndExitCode();
    }
}
```

Run against any Core worktree:
```powershell
dotnet run -nodeReuse:false -p:CoreRepoRoot=<core-worktree-path>
```

## Self-tests

```powershell
dotnet run -nodeReuse:false --project checks\core-harness\CoreHarnessKit.SelfTests\CoreHarnessKit.SelfTests.csproj
```
