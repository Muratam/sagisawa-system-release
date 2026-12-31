namespace ComputerUse.Media;

/// <summary>受けている Chrome のタブ 1 つ。</summary>
sealed class Inlet : ITab
{
    const int Hold = 60;  // 音をためる長さ（ミリ秒）
    const int Silent = 10_000;  // 何も届かなければ、answer を返してもつながらないか、相手が消えたとみなす時間（ミリ秒）。音は途切れずに届くので、絵が止まっていても超えない。

    readonly Action changed;
    readonly Lock gate = new();
    string offered = "";  // 答えた offer の Id
    Reception? reception;
    Gpu? gpu;
    Decoding? decoding;  // 今の接続と GPU のもの。最初の 1 枚が届いたら作る。
    Decoding? stale;  // 切れて要らなくなったもの。合成がまだ絵を使っているかもしれないので、合成のスレッドが次に来たときに捨てる。
    TabState state = new("starting", null, null);

    public Inlet(Action changed) => this.changed = changed;

    public SoundBuffer Sound { get; } = new(Hold);
    public TabState State { get { lock (gate) return state; } }

    public void Set(Description? offer)
    {
        if (offer is null || offer.Id == offered)
            return;
        offered = offer.Id;
        Reception made;
        lock (gate)
        {
            Drop();
            Discard();
            state = state.Status == "running" ? new("disconnected", "media", null) : state with { Answer = null };
            reception = made = new(this);
        }
        Task.Run(() => made.Begin(offer));
    }

    public void Use(Gpu given)
    {
        lock (gate)
        {
            gpu = given;
            (stale, decoding) = (decoding ?? stale, null);
            Discard();
            reception?.Refresh();
        }
    }

    Decoding Decode()
    {
        Decoding? made = null;
        void Now(Action act)
        {
            lock (gate)
                if (made == decoding)
                    act();
        }
        return made = new(gpu!, () => Now(() => Tell("running", null)), () => Now(() => reception?.Refresh()));
    }

    /// <summary>今の接続を捨てる。どのスレッドからでもよい。</summary>
    void Drop()
    {
        reception?.Dispose();
        (reception, stale, decoding) = (null, decoding ?? stale, null);  // 両方があることはない。次のものは、Set で stale を捨てた後にできる。
    }

    /// <summary>合成のスレッドから呼ぶ。</summary>
    void Discard()
    {
        stale?.Dispose();
        stale = null;
    }

    public Picture? Take()
    {
        lock (gate)
        {
            Discard();
            return decoding?.Take();
        }
    }

    void Tell(string status, string? reason, Description? answer = null)
    {
        lock (gate)
        {
            var now = new TabState(status, reason, answer ?? state.Answer);
            if (now == state)
                return;
            state = now;
        }
        changed();
    }

    public void Dispose()
    {
        lock (gate)
        {
            Drop();
            Discard();
        }
    }

    /// <summary>1 回の接続。つなぎ直すたびに作る。</summary>
    sealed class Reception(Inlet inlet) : IDisposable
    {
        const int Every = 50;  // 何も届かない間も、再送の要求などを進める間隔（ミリ秒）

        readonly Frames frames = new();
        readonly Hearing hearing = new(inlet.Sound);
        Receiver? pictures, sounds;
        Peer? peer;
        Timer? timer;
        long answered;  // answer を返した時刻
        volatile bool ended;

        /// <summary>今の接続のときだけ行う。</summary>
        void Now(Action act)
        {
            lock (inlet.gate)
                if (!ended)
                    act();
        }

        public void Begin(Description offer)
        {
            Peer? made = null;
            try
            {
                var (video, audio) = Media.Read(offer.Sdp);
                made = new(stage =>
                {
                    if (stage is Peer.Stage.Disconnected or Peer.Stage.Failed or Peer.Stage.Closed)
                        Task.Run(Lose);
                });
                Peer.Line? picture = null, sound = null;
                var arrivals = new Arrivals(data => picture!.Send(data));
                pictures = new(video, arrivals, data => picture!.Send(data), (body, mark, lost) =>
                {
                    var frame = frames.Add(body, mark, lost);
                    pictures!.Wanting = frames.Wanting;
                    if (frame is not null)
                        Now(() => (inlet.decoding ??= inlet.Decode()).Put(frame));
                });
                sounds = new(audio, arrivals, data => sound!.Send(data), (body, _, lost) => hearing.Add(body, lost));
                picture = made.Receive(video, pictures.Take);
                sound = made.Receive(audio, sounds.Take);
                Now(() => peer = made);
                var answer = made.Answer(offer.Sdp);
                Now(() =>
                {
                    answered = Rtp.Now;
                    timer = new(_ => Tick(), null, Every, Every);
                    inlet.Tell(inlet.state.Status, inlet.state.Reason, new(offer.Id, answer));
                });
            }
            catch (Exception error)  // offer を読めないか、部品が断った。
            {
                Log.Say($"配信元のタブから届いた接続要求に応答できません（{error.Message}）");
                Now(() =>
                {
                    inlet.Drop();
                    inlet.Tell("unavailable", "failed");
                });
            }
            if (ended)
                made?.Dispose();  // 答える間に、次の offer が届いたか、答えられなかった。
        }

        void Tick()
        {
            pictures!.Tick();
            sounds!.Tick();
            if (Rtp.Now - Math.Max(answered, Math.Max(pictures.Heard, sounds.Heard)) <= Silent)
                return;
            if (!peer!.Connected)
                Log.Say("配信元のタブに接続できません。タブを開いた端末の名前を解決できないか、通信が届いていない可能性があります。");
            Lose();
        }

        /// <summary>切れた。つなぎ直すのは、相手（拡張）だけが始める。</summary>
        void Lose() => Now(() =>
        {
            inlet.Drop();
            inlet.Tell("disconnected", "media");
        });

        /// <summary>デコーダーが新しくなった。次のキーフレームから始める。</summary>
        public void Refresh()
        {
            frames.Wanting = true;
            if (pictures is { } found)
                found.Wanting = true;
        }

        public void Dispose()
        {
            lock (inlet.gate)
            {
                ended = true;
                timer?.Dispose();
                peer?.Dispose();
            }
        }
    }
}