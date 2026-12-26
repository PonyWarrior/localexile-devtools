using System.Net.Sockets;
using System.Reflection;
using GameServer.Core.Protocol.Login;

namespace CoreHarnessKit;

public enum OutputFaultKind
{
    None,
    IOException,
    SocketException,
    ObjectDisposedException,
    OperationCanceledException,
    InvalidOperationException,
}

public readonly record struct CapturedPacket(byte[] Bytes, string? Log, long Sequence);

public sealed record OutputFaultSpec(
    OutputFaultKind Kind,
    string? Message = null,
    bool CloseOutput = false,
    bool SetLeavingArea = false,
    bool ClosePlayer = false)
{
    public Exception CreateException() => Kind switch
    {
        OutputFaultKind.IOException => new IOException(Message ?? "Injected half-open IOException"),
        OutputFaultKind.SocketException => new SocketException((int)SocketError.ConnectionReset),
        OutputFaultKind.ObjectDisposedException => new ObjectDisposedException(nameof(FaultingWorldOutput), Message ?? "Injected disposed output"),
        OutputFaultKind.OperationCanceledException => new OperationCanceledException(Message ?? "Injected canceled output"),
        OutputFaultKind.InvalidOperationException => new InvalidOperationException(Message ?? "Injected invalid output state"),
        _ => throw new InvalidOperationException($"No exception for fault kind {Kind}."),
    };
}

/// <summary>
/// Configurable packet sink with injectable half-open socket failures and thread-safe capture.
/// Optionally hooks <see cref="Program.Outgoing"/> to capture real <see cref="Program.Send"/> calls for a <see cref="Player"/>.
/// </summary>
public sealed class FaultingWorldOutput
{
    readonly object _sync = new();
    readonly List<CapturedPacket> _sent = [];
    readonly Queue<OutputFaultSpec> _pendingFaults = new();
    OutputFaultSpec? _persistentFault;
    long _sendCount;
    Player? _targetPlayer;

    public long SendCount => Interlocked.Read(ref _sendCount);

    public IReadOnlyList<CapturedPacket> SentPackets
    {
        get
        {
            lock (_sync) return _sent.ToArray();
        }
    }

    public bool HasFaultQueued
    {
        get
        {
            lock (_sync) return _persistentFault is not null || _pendingFaults.Count > 0;
        }
    }

    public void AttachPlayer(Player player)
    {
        ArgumentNullException.ThrowIfNull(player);
        _targetPlayer = player;
    }

    public void InjectNextFault(
        OutputFaultKind kind,
        string? message = null,
        bool closeOutput = false,
        bool setLeavingArea = false,
        bool closePlayer = false)
    {
        if (kind == OutputFaultKind.None) return;
        lock (_sync)
            _pendingFaults.Enqueue(new OutputFaultSpec(kind, message, closeOutput, setLeavingArea, closePlayer));
    }

    public void SetPersistentFault(
        OutputFaultKind kind,
        string? message = null,
        bool closeOutput = false,
        bool setLeavingArea = false,
        bool closePlayer = false)
    {
        lock (_sync)
            _persistentFault = kind == OutputFaultKind.None
                ? null
                : new OutputFaultSpec(kind, message, closeOutput, setLeavingArea, closePlayer);
    }

    public void ClearFaults()
    {
        lock (_sync)
        {
            _pendingFaults.Clear();
            _persistentFault = null;
        }
    }

    public void Reset()
    {
        lock (_sync)
        {
            _sent.Clear();
            _pendingFaults.Clear();
            _persistentFault = null;
            Interlocked.Exchange(ref _sendCount, 0);
        }
    }

    /// <summary>
    /// Simulates a send through a potentially half-open socket. Evaluates <paramref name="still"/> before capturing or faulting.
    /// Returns false if suppressed by <paramref name="still"/>.
    /// </summary>
    public Task<bool> SendAsync(byte[] bytes, string? log = null, Func<bool>? still = null)
    {
        ArgumentNullException.ThrowIfNull(bytes);
        if (still is not null && !still())
            return Task.FromResult(false);

        OutputFaultSpec? fault;
        lock (_sync)
        {
            fault = _pendingFaults.Count > 0 ? _pendingFaults.Dequeue() : _persistentFault;
        }

        if (fault is not null)
        {
            ApplyStateToggles(fault);
            return Task.FromException<bool>(fault.CreateException());
        }

        Record(bytes, log);
        return Task.FromResult(true);
    }

    public void Record(byte[] bytes, string? log = null)
    {
        ArgumentNullException.ThrowIfNull(bytes);
        long seq = Interlocked.Increment(ref _sendCount);
        byte[] copy = bytes.ToArray();
        lock (_sync) _sent.Add(new CapturedPacket(copy, log, seq));
    }

    /// <summary>
    /// Attaches to <see cref="Program.Outgoing"/> to capture real gateway packets written for <paramref name="player"/>.
    /// Restores the previous callback on dispose.
    /// </summary>
    public IDisposable HookOutgoing(Player player)
    {
        ArgumentNullException.ThrowIfNull(player);
        AttachPlayer(player);
        var prev = Program.Outgoing;
        void Handler(Player target, byte[] bytes)
        {
            if (ReferenceEquals(target, player))
                Record(bytes);
            prev?.Invoke(target, bytes);
        }
        Program.Outgoing = Handler;
        return new OutgoingScope(prev, Handler);
    }

    public static bool OutputEnded(Player player) =>
        player.Closed
        || player.LeavingArea
        || player.Connection.WorldOutput.Closed
        || player.Connection.Ended.Task.IsCompleted;

    public static bool IsOutputFailure(Player player, Exception error) =>
        error is IOException or SocketException or ObjectDisposedException
        || (OutputEnded(player) && error is OperationCanceledException or InvalidOperationException);

    void ApplyStateToggles(OutputFaultSpec fault)
    {
        if (_targetPlayer is not { } player) return;
        if (fault.ClosePlayer) player.Closed = true;
        else if (fault.CloseOutput) player.Connection.WorldOutput.Close();
        if (fault.SetLeavingArea) player.LeavingArea = true;
    }

    sealed class OutgoingScope(Action<Player, byte[]>? previous, Action<Player, byte[]> installed) : IDisposable
    {
        int _disposed;
        public void Dispose()
        {
            if (Interlocked.Exchange(ref _disposed, 1) != 0) return;
            if (ReferenceEquals(Program.Outgoing, installed))
                Program.Outgoing = previous;
        }
    }
}

/// <summary>
/// Server-driven fake peer wrapping a real <see cref="Player"/>, its <see cref="FaultingWorldOutput"/>,
/// and helpers for blocking <see cref="Program.SendGates"/> or toggling disconnect/transition state.
/// </summary>
public sealed class FakePeer : IDisposable
{
    static readonly FieldInfo InstanceBackingField =
        typeof(Player).GetField("<Instance>k__BackingField", BindingFlags.NonPublic | BindingFlags.Instance)
        ?? throw new MissingFieldException(typeof(Player).FullName, "<Instance>k__BackingField");
    static readonly PropertyInfo SessionProperty =
        typeof(Connection).GetProperty("Session", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance)
        ?? throw new MissingMemberException(typeof(Connection).FullName, "Session");

    readonly IDisposable? _outgoingHook;
    int _disposed;

    public FakePeer(
        Player player,
        string name,
        ServerDriven? takesPartIn = null,
        bool hookOutgoing = true)
    {
        ArgumentNullException.ThrowIfNull(player);
        Name = name;
        Player = player;
        Output = new FaultingWorldOutput();
        Output.AttachPlayer(player);

        Program.DriveByServer(player, name, takesPartIn);
        if (hookOutgoing)
            _outgoingHook = Output.HookOutgoing(player);
    }

    public string Name { get; }
    public Player Player { get; }
    public FaultingWorldOutput Output { get; }
    public long SendCount => Output.SendCount;
    public IReadOnlyList<CapturedPacket> SentPackets => Output.SentPackets;

    public SemaphoreSlim SendGate
    {
        get
        {
            var session = SessionProperty.GetValue(Player.Connection)
                ?? throw new InvalidOperationException($"Peer '{Name}' has no session.");
            var ciphersProp = session.GetType().GetProperty("Ciphers", BindingFlags.Public | BindingFlags.Instance)
                ?? throw new MissingMemberException(session.GetType().FullName, "Ciphers");
            var ciphers = (ConnectionCiphers?)ciphersProp.GetValue(session)
                ?? throw new InvalidOperationException($"Peer '{Name}' has no connection ciphers.");
            return Program.SendGates.GetValue(ciphers, static _ => new SemaphoreSlim(1, 1));
        }
    }

    public async Task<IDisposable> BlockSendGateAsync(CancellationToken cancellationToken = default)
    {
        var gate = SendGate;
        await gate.WaitAsync(cancellationToken).ConfigureAwait(false);
        return new GateLease(gate);
    }

    public void InjectNextFailure(
        OutputFaultKind kind,
        string? message = null,
        bool closeOutput = false,
        bool setLeavingArea = false,
        bool closePlayer = false) =>
        Output.InjectNextFault(kind, message, closeOutput, setLeavingArea, closePlayer);

    public void SimulateClose() => Player.Closed = true;

    public void SimulateLeavingArea(bool leaving = true) => Player.LeavingArea = leaving;

    public void SimulateDisconnect(bool closeWorldOutput = true)
    {
        if (closeWorldOutput) Player.Connection.WorldOutput.Close();
        Player.Connection.Ended.TrySetResult();
    }

    /// <summary>Rebinds <see cref="Player.Instance"/> (and therefore <see cref="Player.Area"/>) to simulate a mid-await swap.</summary>
    public void SwapInstance(InstanceState next)
    {
        ArgumentNullException.ThrowIfNull(next);
        InstanceBackingField.SetValue(Player, next);
    }

    public void Dispose()
    {
        if (Interlocked.Exchange(ref _disposed, 1) != 0) return;
        _outgoingHook?.Dispose();
    }

    sealed class GateLease(SemaphoreSlim gate) : IDisposable
    {
        int _released;
        public void Dispose()
        {
            if (Interlocked.Exchange(ref _released, 1) == 0)
                gate.Release();
        }
    }
}
