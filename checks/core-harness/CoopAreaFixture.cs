namespace CoreHarnessKit;

/// <summary>
/// Builds an isolated <see cref="InstanceState"/> + <see cref="GameArea"/> with 1 or 2 server-driven <see cref="FakePeer"/>s
/// and helpers for epoch, area-transition, LeavingArea, and Closed simulation.
/// </summary>
public sealed class CoopAreaFixture : IDisposable
{
    readonly List<FakePeer> _peers = [];
    long _epoch;
    int _disposed;

    public CoopAreaFixture(
        bool coop = false,
        string areaId = "test_area",
        ushort areaHash = 99,
        uint seed = 1,
        bool hookOutgoing = true)
    {
        Layout = new AreaLayout(areaHash, areaId, 100, 100, 10, 10, null, []);
        Instance = new InstanceState();
        Area = Instance.World.Area;

        PeerA = CreatePeer("peer-a", ticket: 1, seed: seed, hookOutgoing);
        if (coop)
            PeerB = CreatePeer("peer-b", ticket: 2, seed: seed, hookOutgoing);
    }

    public static CoopAreaFixture CreateSolo(
        string areaId = "test_area",
        ushort areaHash = 99,
        uint seed = 1,
        bool hookOutgoing = true) =>
        new(coop: false, areaId: areaId, areaHash: areaHash, seed: seed, hookOutgoing: hookOutgoing);

    public static CoopAreaFixture CreateCoop(
        string areaId = "test_area",
        ushort areaHash = 99,
        uint seed = 1,
        bool hookOutgoing = true) =>
        new(coop: true, areaId: areaId, areaHash: areaHash, seed: seed, hookOutgoing: hookOutgoing);

    public AreaLayout Layout { get; }
    public InstanceState Instance { get; }
    public GameArea Area { get; }
    public FakePeer PeerA { get; }
    public FakePeer? PeerB { get; }
    public IReadOnlyList<FakePeer> Peers => _peers;

    public long CurrentEpoch => Interlocked.Read(ref _epoch);

    public long BumpEpoch() => Interlocked.Increment(ref _epoch);

    public bool SameOpenArea(FakePeer peer, GameArea expectedArea, long expectedEpoch)
    {
        ArgumentNullException.ThrowIfNull(peer);
        ArgumentNullException.ThrowIfNull(expectedArea);
        return !peer.Player.Closed
            && !peer.Player.LeavingArea
            && !peer.Player.Connection.WorldOutput.Closed
            && !peer.Player.Connection.Ended.Task.IsCompleted
            && ReferenceEquals(peer.Player.Area, expectedArea)
            && CurrentEpoch == expectedEpoch;
    }

    public InstanceState CreateSecondInstance() => new();

    /// <summary>
    /// Simulates a peer beginning an area transition: optionally sets <see cref="Player.LeavingArea"/>,
    /// bumps the area epoch, removes the peer from the original <see cref="Instance"/>, and swaps to <paramref name="destination"/> if provided.
    /// </summary>
    public long BeginAreaTransition(FakePeer peer, InstanceState? destination = null, bool setLeavingArea = true)
    {
        ArgumentNullException.ThrowIfNull(peer);
        if (setLeavingArea)
            peer.SimulateLeavingArea(true);
        long nextEpoch = BumpEpoch();
        if (destination is not null)
        {
            Instance.RemovePlayer(peer.Player.Id);
            peer.SwapInstance(destination);
            destination.AddPlayer(peer.Player);
        }
        return nextEpoch;
    }

    public void ClosePeer(FakePeer peer)
    {
        ArgumentNullException.ThrowIfNull(peer);
        peer.SimulateClose();
    }

    public void SetLeavingArea(FakePeer peer, bool leaving = true)
    {
        ArgumentNullException.ThrowIfNull(peer);
        peer.SimulateLeavingArea(leaving);
    }

    FakePeer CreatePeer(string name, uint ticket, uint seed, bool hookOutgoing)
    {
        var player = new Player(Layout, ticket, seed) { Instance = Instance };
        var peer = new FakePeer(player, name, takesPartIn: null, hookOutgoing: hookOutgoing);
        Instance.AddPlayer(player);
        _peers.Add(peer);
        return peer;
    }

    public void Dispose()
    {
        if (Interlocked.Exchange(ref _disposed, 1) != 0) return;
        foreach (var peer in _peers)
        {
            peer.Player.Instance?.RemovePlayer(peer.Player.Id);
            peer.Dispose();
        }
    }
}
