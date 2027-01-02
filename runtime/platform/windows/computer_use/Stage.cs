using System.Collections.Concurrent;
using System.Diagnostics;
using System.Drawing.Imaging;
using System.Runtime.InteropServices;
using System.Text.Json;
using ComputerUse.Media;

namespace ComputerUse;

/// <summary>
/// 配信の合成役。窓口（Streams.cs）が、配信のある間だけ動かす。窓と音を取り、配信ごとに 1 つの映像と音にまとめて、WebRTC の側（media/Edge.cs）に渡す。
/// 許可と会話のことは窓口が決め、載せてよい物だけが Scene で届く。変わるたびに、今の様子（Shown）を返す。
/// 物を作り、描き、離すのは、1 つのスレッドだけで行う。ほかのスレッドからは、orders に入れて頼む。
/// </summary>
sealed class Stage
{
    const int Hold = 50;  // アプリの音をためる長さ（ミリ秒）。届く間隔の乱れを吸収し、混ぜてはいけないと分かったら、流す前に捨てる（Ears.cs）。
    const int Check = 100;  // 描いていない間も、窓の様子を調べる間隔（ミリ秒）
    const int Pause = 500;  // GPU か Child Session の取得役を、作り直すまで待つ時間（ミリ秒）
    const int Most = 640 * 1024;  // 1 コマの画像の上限（バイト）。ホスト間の 1 通に収める。

    /// <summary>1 つの配信。</summary>
    sealed class Output(WantStream want, IOutlet outlet)
    {
        public WantStream Want = want;
        public readonly IOutlet Outlet = outlet;
        public Canvas? Canvas;
        public long Due = Stopwatch.GetTimestamp();
        public readonly Pointer Pointer = new();
    }

    readonly Served line;
    readonly ConcurrentQueue<Action> orders = [];
    readonly AutoResetEvent signal = new(false);
    readonly Alarm alarm = new();
    readonly IWebRtc rtc = Connect();
    readonly Mixer mixer = new();
    readonly Takes takes = new(Shrink);
    readonly Ears ears;
    readonly ConcurrentDictionary<(bool ChildSession, uint Process), SoundBuffer> sounds = [];  // 音の元のプロセス → 届いた音
    volatile bool ended;

    // ここから下は、合成のスレッドだけが使う。
    Scene scene = new([], [], [], new(false, [], 0));
    Gpu? gpu;
    readonly Dictionary<string, Subject> near = [];
    readonly Dictionary<string, ITab> tabs = [];
    readonly Dictionary<string, Output> outputs = [];
    Fed? far;
    long retry, look;  // Child Session の取得役を作り直してよい時刻と、次に様子を調べる時刻（Environment.TickCount64）
    byte[] told = [];

    public static void Run(string pipe)
    {
        if (Pipes.Connect(pipe, 10000) is { } stream)
            new Stage(new(stream)).Serve();
    }

    Stage(Served line)
    {
        this.line = line;
        ears = new((process, samples) => Sound(false, process).Write(samples), process => Sound(false, process).Clear(), Wake);
    }

    /// <summary>WebRTC の部品が使えなければ、理由をログに残し、配信を failed と答えるもので続ける。落ちると、窓口が起動し直し続ける。</summary>
    static IWebRtc Connect()
    {
        try
        {
            return Edge.Open();
        }
        catch (Exception error)  // DLL を読めないときなど、種類は決まらない。
        {
            Log.Say(Texts.Unstreamable(error.Message));
            return Edge.Broken();
        }
    }

    SoundBuffer Sound(bool childSession, uint process) => sounds.GetOrAdd((childSession, process), _ => new(Hold));

    void Wake() => signal.Set();

    void Serve()
    {
        var loop = new Thread(Loop) { IsBackground = true, Priority = ThreadPriority.AboveNormal };
        loop.Start();
        line.Read(request =>
        {
            var (id, operation, given) = (request.GetProperty("id").GetInt32(), request.GetProperty("operation").GetString(), request.GetProperty("arguments"));
            if (operation == "mark")
            {
                var (source, mark, now) = (given.GetProperty("source").GetString()!, given.GetProperty("mark").Deserialize<Mark>()!, Now);
                orders.Enqueue(() => Show(source, mark, now));  // 次のコマまでに取り込めばよいので、起こさない。
                return;
            }
            if (operation is "part" or "drop")  // できたものを渡すだけなので、描くのを待たせない。
            {
                var (from, take) = (given.GetProperty("from").GetString()!, given.GetProperty("take").GetString()!);
                line.Send(Reply.Of(id, () => operation == "part" ? takes.Give(from, take, given.GetProperty("index").GetInt32()) : takes.Drop(from, take)));
                return;
            }
            orders.Enqueue(() =>
            {
                try
                {
                    if (operation == "history")
                    {
                        var (history, asked) = (Kept(given.GetProperty("stream").GetString()!), given.GetProperty("history").GetString()!);
                        var stock = history.Look(asked, null, long.MaxValue, long.MaxValue) ?? throw new Refused("missing");
                        line.Send(Reply.Of(id, () => new { now = History.Now, start = stock.Start, end = stock.End }));
                        return;
                    }
                    if (operation == "take")
                    {
                        var taking = given.Deserialize<Taking>(Wire.Names)!;
                        takes.Add(taking, Kept(taking.Stream), make => line.Send(Reply.Of(id, make)));
                        return;
                    }
                    if (operation == "frame")
                    {
                        var (picture, width, height) = Frame(given.GetProperty("stream").GetString()!);
                        Task.Run(() => line.Send(Reply.Of(id, () => Encode(picture, width, height))));  // 圧縮を待つ間も、描き続ける。
                        return;
                    }
                    Set(given.Deserialize<Scene>(Wire.Names)!);
                    line.Send(Reply.Of(id, () => null));
                }
                catch (Refused refused)
                {
                    line.Send(Reply.Refuse(id, refused));
                }
                catch (Exception) when (gpu is null or { Lost: true })
                {
                    line.Send(Reply.Refuse(id, new("failed", new { detail = "GPU" })));  // 作り直してから、scene のとおりに続ける。
                }
            });
            Wake();
        });
        // 窓口が終わったか、配信がなくなった。
        ended = true;
        Wake();
        loop.Join();
    }

    void Loop()
    {
        while (!ended)
        {
            try
            {
                if (gpu is null or { Lost: true })
                    Rebuild();
                while (orders.TryDequeue(out var order))
                    order();
                Tick();
            }
            catch (Exception) when (gpu is null or { Lost: true })  // 途中で失われた。
            {
                Leave();
                Thread.Sleep(Pause);
                continue;
            }
            var next = outputs.Values.Where(each => each.Outlet.Wanted).Select(each => each.Due).Append(long.MaxValue).Min();
            var wait = TimeSpan.FromMilliseconds(Math.Max(0, look - Environment.TickCount64));
            var now = Stopwatch.GetTimestamp();
            alarm.Set(next == long.MaxValue ? wait : TimeSpan.FromTicks(Math.Min(wait.Ticks, next <= now ? 0 : Stopwatch.GetElapsedTime(now, next).Ticks)));
            WaitHandle.WaitAny([signal, alarm]);
        }
        mixer.Dispose();
        ears.Dispose();
        foreach (var each in outputs.Values)
            each.Outlet.Dispose();
        foreach (var each in tabs.Values)
            each.Dispose();
        rtc.Dispose();
        far?.Dispose();
        Leave();
    }

    // --- GPU で作った物 ---

    /// <summary>GPU で作った物を、すべて離す。視聴者・タブ・Child Session の取得役との接続は保つ。</summary>
    void Leave()
    {
        foreach (var each in near.Values)
            each.Dispose();
        near.Clear();
        foreach (var each in outputs.Values)
        {
            each.Canvas?.Dispose();
            each.Canvas = null;
        }
        gpu?.Dispose();
        gpu = null;
        Gpu.Collect();
    }

    void Rebuild()
    {
        if (gpu is not null)
            Leave();
        gpu = new();
        far?.Use(gpu);
        foreach (var each in tabs.Values)
            each.Use(gpu);
        Set(scene);  // 配信ごとの物は、Canvas がないので、ここで作り直す。
    }

    // --- 窓口の指示 ---

    void Set(Scene wanted)
    {
        var revoked = scene.Readable.Revoked != wanted.Readable.Revoked;
        scene = wanted;
        var windows = scene.Windows.Where(each => !each.ChildSession).ToDictionary(each => each.Key);
        Drop(near, windows.ContainsKey);
        foreach (var (key, taken) in windows)
            if (!near.ContainsKey(key))
                near[key] = new(gpu!, taken);
        Drop(tabs, key => scene.Tabs.Any(each => each.Key == key));
        foreach (var (key, offer) in scene.Tabs)
        {
            if (!tabs.TryGetValue(key, out var tab))
                (tabs[key] = tab = rtc.Receive(Wake)).Use(gpu!);
            tab.Set(offer);
        }
        foreach (var (id, output) in outputs.Where(each => scene.Streams.All(one => one.Id != each.Key)).ToList())
        {
            outputs.Remove(id);
            Mix();  // 混ぜるのを先にやめる。
            output.Outlet.Dispose();
            output.Canvas?.Dispose();
        }
        foreach (var want in scene.Streams)
        {
            if (!outputs.TryGetValue(want.Id, out var output))
                outputs[want.Id] = output = new(want, rtc.Send(Wake));
            var (old, fresh) = (output.Want, output.Canvas is null);
            output.Want = want;
            if (fresh || (old.Width, old.Height) != (want.Width, want.Height))
            {
                output.Canvas?.Dispose();
                output.Canvas = new(gpu!, want.Width, want.Height);
            }
            if (fresh || (old.Width, old.Height, old.Fps) != (want.Width, want.Height, want.Fps))
                output.Outlet.Use(gpu!, want.Width, want.Height, want.Fps);
            output.Outlet.Set(want.Viewers);
            output.Outlet.History?.Set(want.History);
            if (revoked)  // 窓から起動した別のアプリの音が、混ざっているかもしれない。どれに入っているかは分からないので、全部を消す。
                output.Outlet.History?.Forget();
            output.Pointer.Keep(source => Shows(want, source));
        }
        takes.Sweep();
        ears.Set(Groups(childSession: false), scene.Readable);
        far?.Set(Beyond());
        look = 0;  // 今の様子を、すぐに返す。
    }

    /// <summary>操作が届いた。その窓を映している配信だけで見せる。</summary>
    void Show(string source, Mark mark, double now)
    {
        foreach (var output in outputs.Values.Where(each => Shows(each.Want, source)))
            output.Pointer.Take(source, mark, now);
    }

    /// <summary>載せてよい窓で、この配信が隠さずに映しているか。</summary>
    bool Shows(WantStream want, string source) => scene.Windows.Any(each => each.Key == source) && want.Windows.Any(each => each.Visible && each.Source == source);

    /// <summary>操作を見せる動きに使う時刻（ミリ秒）</summary>
    static double Now => Stopwatch.GetTimestamp() * 1000.0 / Stopwatch.Frequency;

    static void Drop<T>(Dictionary<string, T> held, Func<string, bool> wanted) where T : IDisposable
    {
        foreach (var (key, each) in held.Where(each => !wanted(each.Key)).ToList())
        {
            held.Remove(key);
            each.Dispose();
        }
    }

    Order Beyond() => new(gpu!.Luid, [.. scene.Windows.Where(each => each.ChildSession)], Groups(childSession: true), scene.Readable);

    /// <summary>配信ごとの、音を取る窓のプロセス。scene.Streams と同じ順</summary>
    uint[][] Groups(bool childSession) => [.. scene.Streams.Select(stream => scene.Windows.Where(each => each.ChildSession == childSession && stream.Windows.Any(part => part.Source == each.Key)).Select(each => each.Inside.Process).Distinct().ToArray())];

    // --- 映像 ---

    void Tick()
    {
        var beyond = scene.Windows.Any(each => each.ChildSession);
        if (far is not null && (!beyond || far.Ended))
        {
            far.Dispose();
            (far, retry) = (null, Environment.TickCount64 + Pause);
        }
        if (beyond && far is null && Environment.TickCount64 >= retry)
        {
            far = new(gpu!, (process, samples) =>
            {
                if (samples is null)
                    Sound(true, process).Clear();
                else
                    Sound(true, process).Write(samples);
            }, Wake);
            far.Set(Beyond());
        }
        foreach (var output in outputs.Values)
        {
            var now = Stopwatch.GetTimestamp();
            if (!output.Outlet.Wanted || output.Due > now)
                continue;
            var step = Stopwatch.Frequency / output.Want.Fps;
            output.Due += Math.Max(1, (now - output.Due) / step + 1) * step;  // 遅れた分は飛ばす。
            Draw(output);
            output.Outlet.Show(output.Canvas!.Convert(), now);
        }
        if (Environment.TickCount64 >= look)
        {
            look = Environment.TickCount64 + Check;
            takes.Sweep();
            far?.Look();
            far?.Done();
            foreach (var each in near.Values)
                each.Take(out _);
        }
        Mix();
        Tell();
    }

    /// <summary>今の設定と、今の絵で描く。窓が使えるかは、ここで確かめ直す。</summary>
    void Draw(Output output)
    {
        var want = output.Want;
        var parts = want.Windows.Where(each => each.Visible).OrderBy(each => each.Z).ToList();
        if (parts.Any(part => scene.Windows.Any(each => each.ChildSession && each.Key == part.Source)))
            far?.Look();
        var layers = new List<(string Source, Layer Layer)>();
        foreach (var part in parts)
        {
            var picture = near.TryGetValue(part.Source, out var window) ? window.Take(out _) : tabs.TryGetValue(part.Source, out var tab) ? tab.Take() : far?.Take(part.Source);
            if (picture is { } found)
                layers.Add((part.Source, new(found, new(part.Rect.X, part.Rect.Y, part.Rect.Width, part.Rect.Height), part.Fit)));
        }
        try
        {
            output.Canvas!.Draw([.. layers.Select(each => each.Layer)], ColorTranslator.FromHtml(want.Background), output.Pointer.Draw(layers, Now));
            gpu!.Flush();
        }
        finally
        {
            far?.Done();
        }
    }

    History Kept(string stream) => (outputs.TryGetValue(stream, out var output) ? output.Outlet : throw new Refused("missing")).History ?? throw new Refused("failed");

    /// <summary>今の 1 コマ。前に描いた絵は使わない。</summary>
    (byte[] Picture, int Width, int Height) Frame(string stream)
    {
        if (!outputs.TryGetValue(stream, out var output))
            throw new Refused("missing");
        Draw(output);
        return (output.Canvas!.Read(), output.Want.Width, output.Want.Height);
    }

    static object Encode(byte[] data, int width, int height)
    {
        var (file, wide, high) = Shrink(data, width, height);
        return new { image = Convert.ToBase64String(file), width = wide, height = high };
    }

    /// <summary>JPEG にする。上限に収まるまで画質を下げ、それでも超えるときだけ縮める。</summary>
    static (byte[] Data, int Width, int Height) Shrink(byte[] data, int width, int height)
    {
        var held = GCHandle.Alloc(data, GCHandleType.Pinned);
        try
        {
            using var picture = new Bitmap(width, height, width * 4, PixelFormat.Format32bppRgb, held.AddrOfPinnedObject());
            for (var scale = 1.0; ; scale *= 0.75)
            {
                using var sized = scale == 1 ? null : Capture.Resize(picture, scale);
                var shown = sized ?? picture;
                foreach (var quality in new[] { 90, 75, 60, 45, 30 })
                {
                    using var file = Capture.Jpeg(shown, quality);
                    if (file.Length <= Most)
                        return (file.ToArray(), shown.Width, shown.Height);
                }
            }
        }
        finally
        {
            held.Free();
        }
    }

    // --- 音 ---

    /// <summary>配信ごとに、どの音をどの大きさで混ぜるかを決め直す。同じ音にまとまった窓が複数あれば、一番大きい音量にする。</summary>
    void Mix()
    {
        var (own, beyond) = (ears.Covers, far?.Covers ?? []);
        var used = new HashSet<(bool, uint)>();
        var made = new List<(IOutlet, Mixer.Voice[])>();
        foreach (var (stream, index) in scene.Streams.Select((each, index) => (each, index)))
        {
            if (!outputs.TryGetValue(stream.Id, out var output))
                continue;
            var gains = new Dictionary<SoundBuffer, double>();
            foreach (var part in stream.Windows)
            {
                if (Voice(part.Source, index) is { } sound)
                    gains[sound] = Math.Max(gains.GetValueOrDefault(sound), part.Volume);
            }
            made.Add((output.Outlet, [.. gains.Select(each => new Mixer.Voice(each.Key, (float)(each.Value * stream.Volume)))]));
        }
        mixer.Set([.. made]);
        foreach (var each in sounds.Keys.Where(each => !used.Contains(each)))
            sounds.TryRemove(each, out _);

        SoundBuffer? Voice(string source, int index)
        {
            if (tabs.TryGetValue(source, out var tab))
                return tab.Sound;
            if (scene.Windows.FirstOrDefault(each => each.Key == source) is not { } window)
                return null;
            var covers = window.ChildSession ? beyond : own;
            if (index >= covers.Length || !covers[index].TryGetValue(window.Inside.Process, out var root))
                return null;
            used.Add((window.ChildSession, root));
            return Sound(window.ChildSession, root);
        }
    }

    // --- 様子 ---

    void Tell()
    {
        SourceState State(Taken window) => window.ChildSession ? far?.State(window.Key) ?? new(window.Key, "starting") : near[window.Key].State;
        SourceState Received(string key)
        {
            var (tab, picture) = (tabs[key], tabs[key].Take());
            return new(key, tab.State.Status, tab.State.Reason, picture?.Width, picture?.Height, tab.State.Answer);
        }
        var now = JsonSerializer.SerializeToUtf8Bytes(new
        {
            shown = new Shown([.. scene.Windows.Select(State), .. scene.Tabs.Select(each => Received(each.Key))],
                              [.. outputs.Select(each => new StreamState(each.Key, each.Value.Outlet.Trouble, [.. each.Value.Outlet.Viewers], each.Value.Outlet.History?.Kept ?? new(null, [])))], far?.Pipe),
        }, Wire.Names);
        if (now.AsSpan().SequenceEqual(told))
            return;
        told = now;
        line.Send(now);
    }
}
