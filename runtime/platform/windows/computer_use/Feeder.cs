using System.IO.Pipes;
using System.Text.Json;
using ComputerUse.Media;

namespace ComputerUse;

/// <summary>
/// Child Session の取得役。操作役（Hand.cs）が起動する。別の画面の窓と音は取れないので、Child Session の中で取り、合成役（Stage.cs）に渡す。
/// 絵は、同じ GPU の共有テクスチャに写す。合成役が描く直前に「look」で尋ねるたびに、窓の状態を確かめて、最新の絵の番号を返す。音は、届くたびに別のパイプで送る（SoundPipe.cs）。
/// GPU が失われるか、合成役の使う GPU が替わったら、取り直す。合成役との接続が切れたら終わる。
/// </summary>
static class Feeder
{
    public static void Run(string pipe)
    {
        using var sounds = SoundPipe.Sender.Connect(pipe);
        if (sounds is null || Pipes.Connect(pipe, 10000) is not { } stream)
            return;
        Gpu? gpu = null;
        Order? order = null;
        var line = new Served(stream);
        var subjects = new Dictionary<string, (Taken Taken, Subject Subject, Outgoing Outgoing)>();
        using var ears = new Ears(sounds.Send, sounds.Hush, () => { });
        line.Read(request =>
        {
            var given = request.GetProperty("arguments");
            line.Send(Reply.Of(request.GetProperty("id").GetInt32(), () => request.GetProperty("operation").GetString() switch
            {
                "set" => Set(given.Deserialize<Order>(Wire.Names)!),
                "look" => new { windows = Ready() ? subjects.Values.Select(each => Look(each.Subject, each.Outgoing)).ToList() : [], covers = ears.Covers },
                _ => throw new Refused("unknown"),
            }, Wire.Names));
        });
        Leave();

        void Leave()
        {
            foreach (var (_, subject, outgoing) in subjects.Values)
                Drop(subject, outgoing);
            subjects.Clear();
            gpu?.Dispose();
            gpu = null;
            Gpu.Collect();
        }

        // GPU が使えるか。使えなければ作り直す。ドライバーが戻る途中では、まだ作れない。
        bool Ready()
        {
            if (order is null || gpu is { Lost: false } && gpu.Luid == order.Gpu)
                return order is not null;
            Leave();
            try
            {
                gpu = new(order.Gpu);
                Take();
                return true;
            }
            catch (Exception)  // 番号ごとに違う例外になる。
            {
                return false;
            }
        }

        object? Set(Order given)
        {
            order = given;
            if (Ready())
                Take();
            ears.Set(order.Groups, order.Readable);
            return null;
        }

        void Take()
        {
            var wanted = order!.Windows.ToDictionary(each => each.Key);
            foreach (var (key, (taken, subject, outgoing)) in subjects.ToList())
                if (wanted.GetValueOrDefault(key) != taken)
                {
                    subjects.Remove(key);
                    Drop(subject, outgoing);
                }
            foreach (var each in order.Windows)
                if (!subjects.ContainsKey(each.Key))
                    subjects[each.Key] = (each, new(gpu!, each), new(gpu!));
        }
    }

    static void Drop(Subject subject, Outgoing outgoing)
    {
        subject.Dispose();
        outgoing.Dispose();
    }

    static Seen Look(Subject subject, Outgoing outgoing)
    {
        if (subject.Take(out var fresh) is not { } picture)
        {
            outgoing.Dispose();  // 使えない間に、前の絵を残さない。次の絵で作り直す。
            return new(subject.State, null, null);
        }
        if (fresh || outgoing.Now is null)
            outgoing.Put(picture);
        return new(subject.State, outgoing.Last, outgoing.Now);
    }
}

/// <summary>Child Session の取得役を使う側。合成役が、Child Session の窓がある間だけ持つ。heard・hush・connected は、別のスレッドから呼ぶ。ほかは合成のスレッドだけが使う。</summary>
sealed class Fed : IDisposable
{
    const int Arrive = 10000;  // 取得役がつながるのを待つ時間（ミリ秒）
    const int Patience = 50;  // 1 回の描画で、応答を待つ時間（ミリ秒）。過ぎたら、その回は Child Session の窓を描かない。
    const int Stuck = 5000;  // これだけ応答がなければ（ミリ秒）、固まったとみなす。

    readonly NamedPipeServerStream server, sounds;
    readonly Action<uint, float[]?> heard;
    readonly Lock gate = new();  // link と order を守る。
    Gpu gpu;
    Link? link;
    Order? order;
    uint process;
    volatile bool ended;
    Task<JsonElement>? asked;
    long since;
    Dictionary<string, Seen> seen = [];
    readonly Dictionary<string, (long Number, Incoming Incoming)> opened = [];
    readonly List<(Incoming Incoming, int Slot)> reading = [];

    /// <summary>heard には、音の元のプロセスと、届いた音を渡す。null なら、ためた分を捨てる。</summary>
    public Fed(Gpu gpu, Action<uint, float[]?> heard, Action connected)
    {
        (this.gpu, this.heard) = (gpu, heard);
        (sounds, server) = (SoundPipe.Serve(Pipe), Pipes.Serve(Pipe));
        Task.Run(() =>
        {
            Connect();
            connected();
        });
    }

    /// <summary>取得役につながせるパイプの名前。</summary>
    public string Pipe { get; } = $"sagisawa-computer_use-{Guid.NewGuid():N}";

    /// <summary>もう使えない。作り直すしかない。</summary>
    public bool Ended => ended;

    /// <summary>Order.Groups と同じ順の、音を取っている元（Ears.Covers）。</summary>
    public Dictionary<uint, uint>[] Covers { get; private set; } = [];

    void Connect()
    {
        try
        {
            using var due = new CancellationTokenSource(Arrive);
            server.WaitForConnectionAsync(due.Token).GetAwaiter().GetResult();
            if (Session.Child is not { } session || !Pipes.Known(server, session, out process))
                throw new IOException();
            lock (gate)
            {
                link = new Link(server);
                if (order is not null)
                    link.Begin("set", order);
            }
            new Thread(() =>  // 取得役は、先に音のパイプにつないでいる。
            {
                SoundPipe.Read(sounds, heard);
                ended = true;
            }) { IsBackground = true, Priority = ThreadPriority.AboveNormal }.Start();
        }
        catch (Exception error) when (Pipes.Cut(error) || error is InvalidOperationException)
        {
            ended = true;
        }
    }

    public void Set(Order given)
    {
        lock (gate)
        {
            order = given;
            link?.Begin("set", given);
        }
        foreach (var key in seen.Keys.Where(key => given.Windows.All(each => each.Key != key)).ToList())
            seen.Remove(key);  // 外した窓の、前に取り寄せた絵を使わない。
    }

    /// <summary>描く直前に呼び、窓の今の姿を取り寄せる。</summary>
    public void Look()
    {
        Done();
        seen = [];
        if (ended || link is not { } to)
            return;
        try
        {
            if (asked is not null && Wait() is null)  // 前に尋ねた分。古いので、尋ね直す。
                return;
            (asked, since) = (to.Begin("look", new { }), Environment.TickCount64);
            if (Wait() is not { } answer)
                return;
            seen = answer.GetProperty("windows").Deserialize<Seen[]>(Wire.Names)!.ToDictionary(each => each.State.Key);
            Covers = answer.GetProperty("covers").Deserialize<Dictionary<uint, uint>[]>()!;
        }
        catch (Refused)  // 切れた。
        {
            ended = true;
        }
        foreach (var (key, (number, incoming)) in opened.ToList())
            if (seen.GetValueOrDefault(key)?.Shared?.Number != number)
            {
                incoming.Dispose();
                opened.Remove(key);
            }

        JsonElement? Wait()
        {
            if (asked!.Wait(Patience))
            {
                var answer = Reply.Open(asked.Result);
                asked = null;
                return answer;
            }
            if (Environment.TickCount64 - since > Stuck)
                ended = true;  // 音のスレッドも真にするので、偽には戻さない。
            return null;
        }
    }

    public SourceState State(string key) => seen.GetValueOrDefault(key)?.State ?? new(key, "starting");

    /// <summary>Look で取り寄せた絵。使えなければ null。Done を呼ぶまで使える。</summary>
    public Picture? Take(string key)
    {
        if (seen.GetValueOrDefault(key) is not { State: { Width: { } width, Height: { } height }, Slot: { } slot, Shared: { } shared })
            return null;
        try
        {
            if (!opened.TryGetValue(key, out var found))
                opened[key] = found = (shared.Number, new Incoming(gpu, shared, process));
            if (reading.FirstOrDefault(each => each.Incoming == found.Incoming) is { Incoming: null })  // 同じ窓を 2 か所に描くなら、読み始めるのは 1 回
            {
                if (!found.Incoming.Take(slot))
                    return null;
                reading.Add((found.Incoming, slot));
            }
            return new(found.Incoming.At(slot), width, height);
        }
        catch (Exception) when (!gpu.Lost)  // 取得役が終わるところ。
        {
            return null;
        }
    }

    /// <summary>描き終えた。</summary>
    public void Done()
    {
        foreach (var (incoming, slot) in reading)
            incoming.Done(slot);
        reading.Clear();
    }

    /// <summary>GPU を作り直した。前の GPU で開いた物を離す。続けて Set を呼ぶ。</summary>
    public void Use(Gpu fresh)
    {
        gpu = fresh;
        Leave();
    }

    void Leave()
    {
        foreach (var (_, incoming) in opened.Values)
            incoming.Dispose();
        opened.Clear();
        reading.Clear();
        seen = [];
    }

    /// <summary>接続を切る。取得役は、自分で終わる。</summary>
    public void Dispose()
    {
        ended = true;
        lock (gate)
            link?.Dispose();
        server.Dispose();
        sounds.Dispose();
        Leave();
    }
}
