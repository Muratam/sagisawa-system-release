using System.Diagnostics;

namespace ComputerUse.Media;

/// <summary>1 つの配信のエンコードと視聴者、履歴。エンコードは 1 回で、全員に同じものを配り、履歴にも入れる。</summary>
sealed class Outlet : IOutlet
{
    const int Between = 1000;  // キーフレームを作る間隔の下限（ミリ秒）。全員の量が増えるので、求めはまとめて 1 回にする。
    const int Silent = 10_000;  // answer を返してもつながらないか、受信の報告（RTCP）が届かなければ、消えたとみなす時間（ミリ秒）
    const int Every = 1000;

    /// <summary>視聴者 1 人。</summary>
    sealed class Watcher(string id)
    {
        public readonly string Id = id;
        public volatile string Status = "answered";
        public volatile string? Answer;
        public volatile Peer? Peer;
        public volatile Peer.Line? Picture, Sound;
        public volatile bool Fresh = true;  // まだキーフレームを送っていない。それまでは、何を送っても映らない。
        public volatile bool Asked;  // キーフレームを求めている。
        public long Heard = Rtp.Now;

        public bool Open => Status != "closed" && Picture is { Open: true };
    }

    readonly Action changed;
    readonly Lock gate = new();
    readonly Speaking speaking = new();
    readonly Timer timer;
    volatile Watcher[] watchers = [];
    Coding? coding;
    long keyed = -Between;

    public Outlet(Action changed, Shelf shelf)
    {
        (this.changed, History) = (changed, new(shelf));
        timer = new(_ => Check(), null, Every, Every);
    }

    public string? Trouble { get; private set; }
    public History History { get; }
    public bool Wanted => History.Id is not null || watchers.Any(each => each.Open);

    /// <summary>answer ができるまでは載せない。</summary>
    public IReadOnlyList<ViewerState> Viewers => [.. watchers.Where(each => each.Answer is not null || each.Status == "closed").Select(each => new ViewerState(each.Id, each.Status, each.Answer))];

    public void Set(IReadOnlyList<Viewer> wanted)
    {
        var old = watchers;
        foreach (var each in old.Where(each => wanted.All(one => one.Id != each.Id)))
            Close(each);
        watchers = [.. wanted.Select(viewer => old.FirstOrDefault(each => each.Id == viewer.Id) ?? Begin(viewer))];
    }

    Watcher Begin(Viewer viewer)
    {
        var watcher = new Watcher(viewer.Id);
        Task.Run(() =>
        {
            Peer? peer = null;
            try
            {
                var (video, audio) = Media.Read(viewer.Offer);
                peer = new(stage =>
                {
                    if (stage == Peer.Stage.Connected && watcher.Status == "answered")
                        (watcher.Heard, watcher.Status) = (Rtp.Now, "connected");
                    else if (stage is Peer.Stage.Disconnected or Peer.Stage.Failed or Peer.Stage.Closed)
                        Close(watcher);
                    changed();
                });
                watcher.Sound = peer.Send(audio, _ => watcher.Heard = Rtp.Now);
                watcher.Picture = peer.Send(video, packet =>
                {
                    watcher.Heard = Rtp.Now;
                    if (Rtp.Asks(packet))
                        watcher.Asked = true;
                });
                watcher.Peer = peer;
                var answer = peer.Answer(viewer.Offer);
                (watcher.Heard, watcher.Answer) = (Rtp.Now, answer);
            }
            catch (Exception error)  // offer を読めないか、部品が断った。
            {
                Log.Say($"視聴端末から届いた接続要求に応答できません（{error.Message}）");
                Close(watcher);
            }
            if (watcher.Status == "closed")
                peer?.Dispose();  // 答える間に want から消えたか、答えられなかった。
            changed();
        });
        return watcher;
    }

    static void Close(Watcher watcher)
    {
        watcher.Status = "closed";
        watcher.Peer?.Dispose();
    }

    void Check()
    {
        foreach (var each in watchers.Where(each => each.Status != "closed" && Rtp.Now - each.Heard > Silent))
        {
            if (each.Status == "answered")
                Log.Say("視聴端末に接続できません。端末の名前を解決できないか、通信が届いていない可能性があります。");
            Close(each);
            changed();
        }
    }

    // --- 映像 ---

    public void Use(Gpu gpu, int width, int height, int fps)
    {
        lock (gate)
        {
            coding?.Dispose();
            Trouble = null;
            Coding? made = null;
            coding = made = new(gpu, width, height, fps, (data, time, key) => Deliver(made!, data, time, key), () => Begin(made!, width, height), () =>
            {
                lock (gate)
                    if (coding == made)
                        Trouble = "encoder";
                changed();
            });
        }
    }

    void Begin(Coding from, int width, int height)
    {
        lock (gate)
            if (from == coding)
                History.Begin(width, height);
    }

    public void Show(nint nv12, long time)
    {
        var since = Rtp.Now - keyed;
        var key = since >= Between && (History.Due(time, since) || watchers.Any(each => each.Open && (each.Fresh || each.Asked)));
        if (key)
        {
            keyed = Rtp.Now;
            foreach (var each in watchers)
                each.Asked = false;
        }
        coding!.Put(nv12, time, key);
    }

    void Deliver(Coding from, ReadOnlySpan<byte> data, long time, bool key)
    {
        lock (gate)
        {
            if (from != coding)
                return;  // 作り直した後に、前のものから届いた。
            foreach (var each in watchers)
            {
                if (!each.Open || each.Fresh && !key)
                    continue;
                each.Fresh = false;
                each.Picture!.Send(data, Stamp(time, 90));
            }
            History.Picture(data, time, key);  // 視聴者を待たせないように、送った後で入れる。
        }
    }

    // --- 音 ---

    public void Sound(ReadOnlySpan<float> samples, long time)
    {
        var packet = speaking.Add(samples, ref time);
        if (packet.IsEmpty)
            return;
        foreach (var each in watchers)
            if (each is { Status: not "closed", Sound: { Open: true } sound })
                sound.Send(packet, Stamp(time, 48));
        History.Sound(packet, time);
    }

    /// <summary>RTP の時刻。映像と音で同じ時計から作るので、相手の側で合う。</summary>
    static uint Stamp(long time, int perMillisecond) => (uint)(time / (Stopwatch.Frequency / 1000 / 10) * perMillisecond / 10);

    public void Dispose()
    {
        timer.Dispose();
        Set([]);
        History.Set(null);
        lock (gate)
        {
            coding?.Dispose();
            coding = null;
        }
    }
}