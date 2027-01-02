using System.Collections.Concurrent;
using System.Diagnostics;
using System.Text.Json;
using ComputerUse.Media;

namespace ComputerUse;

/// <summary>
/// 配信の窓口。管理するホストから届いた want を、窓の番号・アプリの許可・ユーザーの停止と照らし、載せてよい物だけを合成役（Stage.cs）に渡して、今の姿を have で返す。
/// 合成役は、配信がある間だけ動かし、落ちたら起動し直す。窓との結び付きはここで持つので、合成役が落ちても窓は変わらない。
/// 決めるのは 1 つのスレッドだけで行う。ほかのスレッドからは、orders に入れて頼む。時間のかかることは、その外で行い、結果を orders に入れる。
/// </summary>
sealed class Streams
{
    const int Expiry = 120 * 1000;  // want がこれだけ届かなければ（ミリ秒）、その管理するホストの分を全部やめる。
    const int Answer = 10 * 1000;  // 合成役の応答を待つ時間（ミリ秒）。過ぎたら、固まったとみなして起動し直す。
    const int Making = 50 * 1000;  // 履歴からファイルを作るのを待つ時間（ミリ秒）
    const int Picture = 8 * 1000;  // 1 コマを待つ時間（ミリ秒）。頼んだ側は 10 秒で諦める。長く待たせると、ランタイムが操作プログラムの全体を終わらせる。
    const int Steady = 60 * 1000;  // これだけ動き続けたら（ミリ秒）、起動し直すまでの時間を最初に戻す。
    const int Again = 1000;  // 前の起動で決めた窓が見つかるまで、探し直す間隔（ミリ秒）
    const int Pace = 100;  // 移動・ドラッグの途中・入力だけを知らせる間隔（ミリ秒）
    static readonly int[] Pauses = [0, 1000, 5000, 30000];  // 続けて落ちたときに、起動し直すまで待つ時間（ミリ秒）

    static readonly (string, string) Halted = ("denied", "stopped_by_user");

    /// <summary>1 つの管理するホスト。</summary>
    sealed class Manager
    {
        public Want Want = new([], []);
        public long At;  // 最後に want が届いた時刻
        public byte[]? Told;
    }

    /// <summary>窓のソース 1 つ。</summary>
    sealed class Source(WantSource want)
    {
        public readonly WantSource Want = want;
        public (Sight Sight, bool ChildSession, int Number)? Window;  // 番号か、前の起動で決めた窓から決めた窓。まだなら null
        public long Due;  // Window がまだのとき、次に探してよい時刻（Environment.TickCount64）。探している間は long.MaxValue
        public (string Status, string? Reason) Wait = ("starting", null);  // Window がまだのときの様子
        public (string Status, string Reason)? End;  // 次の PUT まで戻らない
        public bool Asked;  // 許可を尋ねた。
        public Trail? Trail;  // 最近の操作。知らせる間だけ持つ。
    }

    readonly Desk desk;
    readonly Permits permits;
    readonly ChildSession childSession;
    readonly Func<bool> connected;
    readonly Action<string, byte[]> report;
    readonly Action<IEnumerable<string>> keep;
    readonly BlockingCollection<Action> orders = [];
    readonly string pin = Guid.NewGuid().ToString("N");

    readonly Dictionary<string, Manager> managers = [];
    readonly Dictionary<string, Source> sources = [];
    readonly HashSet<string> stopped;  // ユーザーが止めた配信とソースの番号。want から消えても、起動し直しても忘れない。管理するホストとしばらく切れた後で、同じ番号がまた届いても、始め直さないため。
    Shown shown = new([], [], null);
    long acted;  // 最後の操作の時刻（Unix 時刻、ミリ秒）。時計が戻っても、必ず増やす。
    long paced;  // 操作を最後に知らせた時刻（Stopwatch）
    string? fed;  // 起動を頼み終えた Child Session の取得役の、パイプの名前

    // 合成役
    Link? link;
    string stage = "";  // 起動ごとの印。動かしていなければ空
    byte[]? given;  // 最後に渡した Scene
    int failures;
    long began, retry;

    /// <summary>ユーザーに見せる、配信の数と、AI が最後に見た時刻。</summary>
    public (int Count, DateTime? Seen) Now { get; private set; }

    /// <summary>Now が変わった。</summary>
    public event Action? Changed;

    /// <summary>connected は、ユーザーが接続しているか。report には、管理するホストの名前と have を渡す。stopped は、前の起動までに止めた番号で、変わると keep に全部を渡す。</summary>
    public Streams(Desk desk, Permits permits, ChildSession childSession, Func<bool> connected, Action<string, byte[]> report, IEnumerable<string> stopped, Action<IEnumerable<string>> keep)
    {
        (this.desk, this.permits, this.childSession, this.connected, this.report, this.stopped, this.keep) = (desk, permits, childSession, connected, report, [.. stopped], keep);
        permits.Changed += Refresh;
        childSession.Changed += Refresh;
        desk.Watch(Show);
        new Thread(Run) { IsBackground = true }.Start();
    }

    /// <summary>接続・許可・Child Session のどれかが変わった。</summary>
    public void Refresh() => orders.Add(() => { });

    /// <summary>管理するホストから want が届いた。変わっていなくても、have を返す。</summary>
    public void Accept(string from, Want want) => orders.Add(() =>
    {
        if (!managers.TryGetValue(from, out var manager))
            managers[from] = manager = new();
        (manager.Want, manager.At, manager.Told, given) = (want, Environment.TickCount64, null, null);
    });

    /// <summary>今の 1 コマ。受け取り済みの want のとおりに描き直したもの。合成役が起動中か、時間内に描けなければ断る。</summary>
    public object Frame(string from, string stream) => Ask("frame", from, stream, new { stream }, Picture);

    /// <summary>履歴の範囲を調べるか、取り出すか、できたものを渡すか、捨てる。できたものの番号（take）は、合成役が from と照らす。</summary>
    public object Fetch(string operation, JsonElement given) => Ask(operation, given.GetProperty("from").GetString()!, given.TryGetProperty("stream", out var stream) ? stream.GetString() : null, given, operation == "take" ? Making : Picture);

    /// <summary>合成役に頼んで待つ。受け取り済みの want を、先に渡す。stream が null なら、配信は確かめない。</summary>
    object Ask(string operation, string from, string? stream, object given, int limit)
    {
        var due = Environment.TickCount64 + limit;
        var asked = new TaskCompletionSource<Task<JsonElement>>();
        orders.Add(() =>
        {
            Settle();  // 受け取り済みの want を、先に合成役に渡す。
            try
            {
                if (stream is not null && (!managers.TryGetValue(from, out var manager) || manager.Want.Streams.All(each => each.Id != stream) || stopped.Contains(stream)))
                    throw new Refused("missing");
                asked.SetResult(link?.Begin(operation, given) ?? throw new Refused("failed"));
            }
            catch (Refused refused)
            {
                asked.SetException(refused);
            }
        });
        bool Wait(Task task) => Task.WhenAny(task, Task.Delay((int)Math.Max(0, due - Environment.TickCount64))).Result == task;
        if (!Wait(asked.Task) || asked.Task.GetAwaiter().GetResult() is not { } answer || !Wait(answer))
            throw new Refused("failed");
        return Reply.Open(answer.Result);
    }

    /// <summary>ユーザーが止めた。Now に出るまで待つ。同じ番号では、もう始めない。止めたことは、want に載っている間、have で返し続ける。</summary>
    public void Stop()
    {
        var done = new ManualResetEventSlim();
        orders.Add(() =>
        {
            foreach (var (key, source) in sources)
            {
                source.End ??= Halted;
                stopped.Add(key);
                permits.Leave(key);
            }
            stopped.UnionWith(managers.Values.SelectMany(each => each.Want.Streams).Select(each => each.Id));
            keep([.. stopped]);
            Settle();
            done.Set();
        });
        done.Wait(Answer);
    }

    /// <summary>操作の位置と種類を、合成役に渡し、頼まれたソースでは覚える。取らせていない窓の分は、合成役が捨てる。</summary>
    void Show(bool childSession, Mark mark) => orders.Add(() =>
    {
        acted = Math.Max(DateTimeOffset.UtcNow.ToUnixTimeMilliseconds(), acted + 1);
        foreach (var (key, source) in sources.Where(each => each.Value.Window is { } window && (window.ChildSession, window.Sight.Identity.Handle) == (childSession, mark.Window)))
        {
            if (mark.Gesture != Gesture.Cancel)
                link?.Tell("mark", new { source = key, mark });
            source.Trail?.Add(mark, acted);
        }
    });

    void Run()
    {
        while (true)
        {
            if (orders.TryTake(out var order, Rest()))
                do
                    order();
                while (orders.TryTake(out order));
            foreach (var (from, _) in managers.Where(each => Environment.TickCount64 - each.Value.At > Expiry).ToList())
                managers.Remove(from);
            Settle();
        }
    }

    /// <summary>次に見直すまでの時間（ミリ秒）。間引いた操作があれば、知らせてよくなるまで。</summary>
    int Rest() => managers.Count == 0 ? Timeout.Infinite : sources.Values.Any(each => each.Trail is { Waiting: true }) ? (int)Math.Ceiling(Math.Max(0, Pace - Stopwatch.GetElapsedTime(paced).TotalMilliseconds)) : 1000;

    // --- 今の want・許可・様子に合わせる ---

    void Settle()
    {
        var wanted = managers.Values.SelectMany(each => each.Want.Sources).Where(each => each.Type == "computer_use").DistinctBy(each => each.Key).ToDictionary(each => each.Key);
        var streams = managers.Values.SelectMany(each => each.Want.Streams).DistinctBy(each => each.Id).ToList();
        foreach (var (key, source) in sources.Where(each => !wanted.ContainsKey(each.Key)).ToList())
        {
            sources.Remove(key);
            permits.Leave(key);
        }
        foreach (var want in wanted.Values)
            if (!sources.ContainsKey(want.Key))
                Bind(sources[want.Key] = new(want));
        foreach (var source in sources.Values.Where(each => each is { End: null, Window: null } && Environment.TickCount64 >= each.Due))
            Seek(source);
        var states = sources.ToDictionary(each => each.Key, each => Judge(each.Value));
        Direct([.. streams.Where(each => !stopped.Contains(each.Id))], [.. sources.Values.Where(each => Takes(each, states[each.Want.Key]))]);
        Trace(wanted, states);
        foreach (var (from, manager) in managers.ToList())
        {
            var have = JsonSerializer.SerializeToUtf8Bytes(new Have([.. manager.Want.Sources.Select(each => each.Type == "computer_use" ? states[each.Key] with { Pointer = sources[each.Key].Trail?.Told } : Received(each.Key))], [.. manager.Want.Streams.Select(State)]), Wire.Names);
            if (manager.Told is null || !have.AsSpan().SequenceEqual(manager.Told))
                report(from, manager.Told = have);
            if (manager.Want is { Sources.Length: 0, Streams.Length: 0 })
                managers.Remove(from);
        }
        var seen = managers.Values.SelectMany(each => each.Want.Sources).Select(each => DateTime.TryParse(each.SeenAt, out var at) ? at : (DateTime?)null).Max();
        var now = (streams.Count(each => !stopped.Contains(each.Id)), seen);
        if (now == Now)
            return;
        Now = now;
        Changed?.Invoke();
    }

    /// <summary>操作を覚えるのを、今の want と様子に合わせ、知らせる時が来た分を have に載せる。載せてはいけなくなったソースの分は、すぐに捨てる。</summary>
    void Trace(Dictionary<string, WantSource> wanted, Dictionary<string, HaveSource> states)
    {
        foreach (var (key, source) in sources)
        {
            var state = states[key];
            source.Trail = wanted[key].Pointer && Takes(source, state) ? source.Trail ?? new() : null;
            if (source.Trail is { } trail && state is { Width: { } width, Height: { } height })
                trail.Size = new(width, height);
        }
        var trails = sources.Values.Select(each => each.Trail).OfType<Trail>().ToList();
        if (!trails.Any(each => each.Urgent) && (!trails.Any(each => each.Waiting) || Stopwatch.GetElapsedTime(paced).TotalMilliseconds < Pace))
            return;
        paced = Stopwatch.GetTimestamp();
        foreach (var trail in trails)
            trail.Tell();
    }

    /// <summary>窓を探してよいか。前の起動で番号を決めたのに、どの窓だったかを確かめる材料がなければ、同じ番号でも別の窓なので使わない。</summary>
    void Bind(Source source)
    {
        if (stopped.Contains(source.Want.Key))
        {
            source.End = Halted;
            return;
        }
        if (source.Want is { Window: null, Pin: { } old } && old != pin)
            source.End = ("unavailable", "gone");
    }

    /// <summary>番号か、前に決めた窓から、窓を決める。以後は番号を見ない。前に決めた窓がまだ残っているかもしれない間は、見つかるまで探し直す。</summary>
    void Seek(Source source)
    {
        source.Due = long.MaxValue;
        Task.Run(() =>
        {
            var past = source.Want.Window;
            var found = desk.Seen(source.Want.Number, past);
            var wait = found is null && past is not null ? Remains(past) : null;
            orders.Add(() =>
            {
                (source.Window, source.Due) = (found, Environment.TickCount64 + Again);
                if (wait is { } state)
                    source.Wait = state;
                else if (found is null)
                    source.End ??= ("unavailable", past is null ? "missing" : "gone");
            });
        });
    }

    /// <summary>一覧にない窓が、まだ残っているかもしれないときの様子。なくなっていれば null。Child Session の窓は、操作役が動くまで調べられないので、そのプロセスが終わるまで待つ。</summary>
    static (string, string?)? Remains(Known past) =>
        past.ChildSession ? Sights.Started(past.Identity.Program.Process) == past.Identity.Program ? ("disconnected", "child_session") : null
            : Sights.Still(past.Identity, past.Inside) ? ("unavailable", "minimized") : null;

    /// <summary>窓のソースの今の姿。許可がなければ、ここでユーザーに尋ねる。</summary>
    HaveSource Judge(Source source)
    {
        HaveSource State(string status, string? reason = null, string? target = null, int? width = null, int? height = null) =>
            new(source.Want.Key, pin, status, reason, status != "denied" && source.Window is { } window && permits.Of(window.Sight.App) >= Level.Read, target, width, height, null, null,
                source.Window?.Number, source.Window is { Sight: { Inside: { } inside } sight, ChildSession: var childSession } ? new(sight.Identity, inside, childSession) : null);
        HaveSource End(string status, string reason)
        {
            source.End = (status, reason);
            permits.Leave(source.Want.Key);
            return State(status, reason);
        }
        if (source.End is var (ended, why))
            return State(ended, why);
        if (source.Window is not { } bound)
            return State(source.Wait.Status, source.Wait.Reason);
        var app = bound.Sight.App;
        if (app.Closed || bound.Sight.Inside is null)
            return End("unavailable", "restricted");
        var level = permits.Of(app);
        if (level == Level.Deny)
            return End("denied", "declined");
        if (bound.ChildSession && childSession.State == ChildSession.Stage.Closed)
            return End("unavailable", "gone");
        if (!connected())
        {
            source.Asked = false;  // 停止は、尋ねていたことを取り消す。つながったら、尋ね直す。
            return State("disconnected", "off");
        }
        if (level < Level.Read)
        {
            if (!source.Asked)
                permits.Ask(app, source.Want.Owner, source.Want.Who, source.Want.Key);
            else if (!permits.Awaits(source.Want.Key))
                return End("unavailable", "unasked");  // 頼んだ会話が終わった。待ち続けず、次の PUT で、その会話の名前で尋ね直せるようにする。
            source.Asked = true;
            return State("waiting", "permission", app.Name);
        }
        source.Asked = false;
        var state = shown.Sources.FirstOrDefault(each => each.Key == source.Want.Key) ?? new(source.Want.Key, "starting");
        return state.Reason is "gone" or "failed" ? End(state.Status, state.Reason) : State(state.Status, state.Reason, null, state.Width, state.Height);
    }

    /// <summary>合成役に取らせてよいか。</summary>
    static bool Takes(Source source, HaveSource state) => source.End is null && source.Window is not null && state.Status is "starting" or "running" or "unavailable";

    /// <summary>タブのソースの、合成する側から見た姿。</summary>
    HaveSource Received(string key)
    {
        var state = shown.Sources.FirstOrDefault(each => each.Key == key) ?? new(key, "starting");
        return new(key, null, state.Status, state.Reason, false, null, state.Width, state.Height, null, state.Answer);
    }

    HaveStream State(WantStream want)
    {
        if (stopped.Contains(want.Id))
            return new(want.Id, stage, "failed", "stopped_by_user", [], new(null, []));
        var state = shown.Streams.FirstOrDefault(each => each.Id == want.Id);
        var trouble = state is not null ? state.Trouble : failures >= Pauses.Length ? "failed" : null;
        return new(want.Id, stage, trouble is not null ? "failed" : state is null ? "starting" : "running", trouble, state?.Viewers ?? [], state?.History ?? new(null, []));
    }

    // --- 合成役 ---

    /// <summary>合成役に、今の全部を渡す。変わっていなければ渡さない。配信がなければ終わらせる。</summary>
    void Direct(WantStream[] streams, Source[] taken)
    {
        if (streams.Length == 0)
        {
            link?.Dispose();  // 接続が切れると、自分で終わる。
            (link, stage, given, shown, failures, retry) = (null, "", null, new([], [], null), 0, 0);
            return;
        }
        if (shown.Feed is { } feed && feed != fed && childSession.Feed(feed))
            fed = feed;
        if (link is null)
        {
            if (Environment.TickCount64 >= retry)
                Launch();
            return;
        }
        var used = streams.SelectMany(each => each.Windows).Select(each => each.Source).ToHashSet();
        var tabs = managers.Values.SelectMany(each => each.Want.Sources).Where(each => each.Type == "chrome" && used.Contains(each.Key)).DistinctBy(each => each.Key);
        var scene = new Scene([.. taken.Where(each => used.Contains(each.Want.Key)).Select(each => new Taken(each.Want.Key, each.Window!.Value.ChildSession, each.Window.Value.Sight.Identity, each.Window.Value.Sight.Inside!.Value))],
                              [.. tabs.Select(each => new Tab(each.Key, each.Offer))], streams, permits.Readable);
        var data = JsonSerializer.SerializeToUtf8Bytes(scene, Wire.Names);
        if (given is not null && data.AsSpan().SequenceEqual(given))
            return;
        given = data;
        var asked = link;
        try
        {
            var answer = asked.Begin("set", scene);
            Task.Delay(Answer).ContinueWith(_ => { if (!answer.IsCompleted) asked.Hang(); });
        }
        catch (Refused) { }  // 切れたところ。すぐに Lost が届く。
    }

    void Launch()
    {
        retry = long.MaxValue;  // 結果が出るまで、重ねて起動しない。
        began = Environment.TickCount64;
        var mine = stage = Guid.NewGuid().ToString("N");
        var name = $"sagisawa-computer_use-{Guid.NewGuid():N}";
        Task.Run(() =>
        {
            Process? process = null;
            using var server = Pipes.Serve(name);
            try
            {
                process = Job.Add(Process.Start(new ProcessStartInfo(Environment.ProcessPath!, ["stream", name]))!);
                using var due = new CancellationTokenSource(Answer);
                server.WaitForConnectionAsync(due.Token).GetAwaiter().GetResult();
                var made = new Link(server, said => orders.Add(() =>
                {
                    if (stage == mine)
                        shown = said.GetProperty("shown").Deserialize<Shown>(Wire.Names)!;
                }));
                orders.Add(() =>
                {
                    if (stage == mine)
                        link = made;
                    else
                        made.Dispose();  // 起動する間に、配信がなくなった。
                });
                made.Wait(Timeout.Infinite);
                if (made.Hung)
                    process.Kill();
                process.WaitForExit(3000);
            }
            catch (Exception error) when (Pipes.Cut(error) || error is System.ComponentModel.Win32Exception or InvalidOperationException) { }
            finally
            {
                if (process is { HasExited: false })
                    process.Kill();
                process?.Dispose();
                orders.Add(() => Lost(mine));
            }
        });
    }

    /// <summary>合成役が終わった。まだ要るなら、起動し直す。</summary>
    void Lost(string ended)
    {
        if (stage != ended)
            return;  // 配信がなくなって、こちらから終わらせた。
        if (Environment.TickCount64 - began > Steady)
            failures = 0;
        retry = Environment.TickCount64 + Pauses[Math.Min(failures++, Pauses.Length - 1)];
        (link, given, shown) = (null, null, new([], [], null));
    }
}
