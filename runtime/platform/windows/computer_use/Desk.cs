using System.Text.Json;
using System.Text.Json.Nodes;

namespace ComputerUse;

/// <summary>窓の一覧と担当。会話からの要求は、どれもここで担当と許可を確かめてから、作業役に渡す。本人の画面と裏の画面の窓を、同じに扱う。connected は、本人が接続しているか。</summary>
sealed class Desk(Permits permits, Func<bool> connected, Back back)
{
    /// <summary>Number は会話に渡す番号。この操作プログラムが動いている間、別の窓に使い回さない。</summary>
    sealed record Window(int Number, IScreen Screen, Sight Sight)
    {
        public App App => Sight.App;
    }

    const int Whole = 40000;  // 1 つの要求の全体の期限（ミリ秒）。残りが次の処理の期限（Doer.Within）に足りなければ始めないので、必ずこの中で終わる。ランタイムが待つ時間（runtime/computer_use/__init__.py）より短くする。
    const int Opening = 15000;  // 起動したアプリの窓が出るのを待つ時間（ミリ秒）

    readonly IScreen[] screens = [new Here(), back];
    readonly Lock looking = new();  // 窓を調べ直すのは 1 つずつ。古い結果で、新しい窓を消さない。
    readonly Lock gate = new();  // 下の 4 つを守る。
    List<Window> windows = [];  // 今ある窓。画面ごとに、手前から順
    int count;
    readonly Dictionary<string, Seat> seats = [];  // 会話 → 担当
    CancellationTokenSource halt = new();  // 停止のたびに取り替える。
    readonly string pin = Guid.NewGuid().ToString("N")[..8];  // この起動の印。本人の画面が前の起動の番号を送っても、別の窓に使わない。

    /// <summary>担当が変わった回数。</summary>
    public int Moves { get; private set; }

    /// <summary>Moves が増えた。gate の中で起きるので、受ける側はすぐに戻る。</summary>
    public event Action? Changed;

    /// <summary>1 つの会話の担当。Who は本人に見せる会話の名前。Held は窓の番号で、その窓から開いた窓（メニューやダイアログ）も扱える。作業役は、画面ごとに 1 つ。</summary>
    sealed class Seat
    {
        readonly Dictionary<IScreen, Doer> workers = [];

        public string Who = "";
        public HashSet<int> Held { get; } = [];
        public Doer At(IScreen screen) => workers.TryGetValue(screen, out var found) ? found : workers[screen] = screen.Worker();

        /// <summary>途中の処理も止める。次に使うときは、新しい作業役になる。</summary>
        public void Stop()
        {
            foreach (var worker in workers.Values)
                worker.Dispose();
            workers.Clear();
        }
    }

    /// <summary>これから行う操作の位置と種類を、heard に渡す。裏の画面の窓なら真を添える。</summary>
    public void Watch(Action<bool, Mark> heard)
    {
        foreach (var screen in screens)
            screen.Marked += mark => heard(screen == back, mark);
    }

    public object List(string owner)
    {
        var roots = Look().Where(each => Root(each).Number == each.Number).ToList();
        return new { windows = roots.Select(each => Describe(each, owner)), back = back.State };
    }

    string Id(Window window) => $"{pin}-{window.Number}";

    /// <summary>本人の画面に見せる一覧。会話に返すもの（List）と違い、許可していないアプリの題名も、どの会話が担当しているかも入る。</summary>
    public object Windows()
    {
        var roots = Look().Where(each => Root(each).Number == each.Number).ToList();
        lock (gate)
            return new
            {
                windows = roots.Select(each => new
                {
                    window = Id(each), app = each.App.Name, origin = each.App.Origin, title = each.Sight.Title, back = each.Screen == back, permission = Permission(each), hidden = each.Sight.Hidden,
                    holder = Holder(each) is { } owner ? new { owner, who = seats[owner].Who } : null,
                }).ToList(),
            };
    }

    /// <summary>
    /// 本人が、窓の担当を会話 to に変える。null なら、どの会話のものでもなくす。1 つでも使えない窓があれば、どれも変えない。アプリの許可は変えず、会話が使うときに尋ねる。
    /// 前の会話は、途中の操作を止め、1 回だけの許可と確認待ちを消してから外す。
    /// </summary>
    public void Assign(string[] ids, (string Owner, string Who)? to)
    {
        var shown = Look();
        var wanted = ids.Select(id => Root(shown.FirstOrDefault(each => Id(each) == id) ?? throw new Refused("gone"))).DistinctBy(each => each.Number).ToList();
        if (to is not null && wanted.Any(each => each.App.Closed))
            throw new Refused("closed");
        lock (gate)
            foreach (var window in wanted)
            {
                var old = Holder(window);
                if (old == to?.Owner)
                    continue;
                if (old is not null)
                {
                    seats[old].Stop();
                    Drop(old, window.Number);
                }
                if (to is var (owner, who))
                    Take(owner, who, window.Number);
            }
    }

    /// <summary>番号の窓と、裏の画面のものか。なければ null。担当も許可も確かめない。配信（Streams.cs）が使う。</summary>
    public (Sight, bool)? Seen(long number) => Look().FirstOrDefault(each => each.Number == number) is { } found ? (found.Sight, found.Screen == back) : null;

    /// <summary>窓を担当する。needs までの許可がなければ、担当せずに本人に尋ねる。</summary>
    public object Attach(string owner, string who, string id, int number, Level needs, int wait)
    {
        var halted = Halted();
        var window = Root(Find(number));
        if (Holder(window) is { } holder && holder != owner)
            throw new Refused("held");
        permits.Need(window.App, needs, owner, who, id, wait, halted);
        window = Root(Find(number));  // 答えを待つ間に閉じたかもしれない。
        lock (gate)
        {
            if (halted.IsCancellationRequested || !connected())  // すでに会話には断っている。担当だけを残さない。
                throw new Refused("stopped");
            if (Holder(window) is { } other && other != owner)
                throw new Refused("held");
            Take(owner, who, window.Number);
        }
        return Describe(window, owner);
    }

    /// <summary>裏の画面でアプリを起動し、出た窓を返す。担当はしない。</summary>
    public object Start(string owner, string who, string id, string path, int wait)
    {
        var end = Environment.TickCount64 + Whole;
        var halted = Halted();
        if (back.State != Back.Stage.Open)
            throw back.Unready();
        path = Apps.Real(path);
        var app = Apps.At(path);
        permits.Need(app, Level.Operate, owner, who, id, wait, halted);
        if (Apps.Running(path))  // 二重の起動を、動いている方の窓に渡すアプリがある。本人の窓が前に出てしまう。
            throw new Refused("elsewhere", new { app = app.Name });
        List<Window> Mine() => [.. Look().Where(each => each.Screen == back && each.App.Key == app.Key && Root(each).Number == each.Number)];
        var before = Mine().Select(each => each.Number).ToHashSet();
        if (halted.IsCancellationRequested || !connected())  // 調べる間に止められたかもしれないので、起動の直前に確かめる。
            throw new Refused("stopped");
        back.Start(path);
        var due = Math.Min(Environment.TickCount64 + Opening, end);
        List<Window> found;
        while (!(found = Mine()).Any(each => !before.Contains(each.Number)) && Environment.TickCount64 < due && !halted.IsCancellationRequested)
            Thread.Sleep(200);
        return new { windows = found.Select(each => Describe(each, owner)) };
    }

    public object Release(string owner, int number)
    {
        lock (gate)
            if (seats.TryGetValue(owner, out var seat) && seat.Held.Contains(number))
            {
                Drop(owner, number);
                return new { window = number };
            }
        throw new Refused("window");
    }

    /// <summary>担当に加える。gate を取ってから呼ぶ。</summary>
    void Take(string owner, string who, int number)
    {
        if (!seats.TryGetValue(owner, out var seat))
            seats[owner] = seat = new();
        seat.Who = who;
        if (seat.Held.Add(number))
            Moved();
    }

    /// <summary>担当から外す。gate を取ってから呼ぶ。</summary>
    void Drop(string owner, int number)
    {
        seats[owner].Held.Remove(number);
        permits.Withdraw(owner);  // 手放した窓は、ほかの会話が変えられる。
        if (seats[owner].Held.Count == 0)
            Leave(owner);
        Moved();
    }

    void Moved()
    {
        Moves++;
        Changed?.Invoke();
    }

    /// <summary>窓の中を見るか、操作する。操作の後で断るときは、操作が済んだかを添える。</summary>
    public JsonObject Use(string owner, string who, string id, int number, string operation, JsonElement given) =>
        Use(owner, who, id, number, operation, given, Environment.TickCount64 + Whole);

    JsonObject Use(string owner, string who, string id, int number, string operation, JsonElement given, long due)
    {
        var (_, worker) = Own(owner, number);
        return worker.InTurn(() => Use(worker, owner, who, id, number, operation, given, due));
    }

    JsonObject Use(Doer worker, string owner, string who, string id, int number, string operation, JsonElement given, long due)
    {
        void Hurry()
        {
            if (Environment.TickCount64 + worker.Within(given) > due)
                throw new Refused("late");
        }
        var acting = Elements.Acts.Contains(operation) || Elements.Touches.Contains(operation);
        var needs = acting ? Level.Operate : Level.Read;
        var (window, _) = Own(owner, number);  // 順番を待つ間に、変わったかもしれない。
        permits.Need(window.App, needs, owner, who, id);
        if (Elements.Touches.Contains(operation) && window.Screen != back)
            throw new Refused("own_screen");
        Hurry();
        var before = acting ? Under(Root(window)).Select(each => each.Number).ToHashSet() : [];
        JsonObject? answer = null;
        Refused? failure = null;
        try
        {
            for (string? approved = null; answer is null;)
                try
                {
                    answer = JsonObject.Create(worker.Ask(operation, Aim(window), given, approved));
                }
                catch (Refused refused) when (refused.Message == "confirm")
                {
                    var important = ((JsonElement)refused.More).Deserialize<Important>()!;
                    Own(owner, number);  // 調べる間に止められたか、閉じたなら、尋ねない。
                    permits.Need(window.App, needs, owner, who, id);
                    Hurry();  // 許可を使い切ってから、時間が足りずにやめない。
                    permits.Spend(new(owner, who, window.App, number, important, id));
                    approved = important.Print;  // 使い切った後で中身が変わっていれば、作業プロセスがまた断り、尋ね直す。
                }
        }
        catch (Refused refused)
        {
            failure = refused;
        }
        if (acting && failure is not { Outcome: Outcome.Stopped })
            permits.Withdraw(owner);  // 相手が変わったので、前に見せた内容への許可は使わせない。
        try
        {
            // 待つ間に窓が替わったか、本人が許可を取り消したら、結果を渡さない。
            (window, _) = Own(owner, number);
            permits.Need(window.App, needs, owner, who, id);
        }
        catch (Refused refused)
        {
            if (acting && failure is null && refused.Message == "gone")
                return new() { ["confirmed"] = true, ["closed"] = true };
            throw new Refused(refused.Message, refused.More, failure?.Outcome ?? (!acting ? Outcome.Stopped : answer!["confirmed"]!.GetValue<bool>() ? Outcome.Done : Outcome.Unknown));
        }
        if (failure is not null)
            throw failure;
        if (acting)
        {
            var root = Root(window);
            answer!["opened"] = JsonSerializer.SerializeToNode(Under(root).Where(each => !before.Contains(each.Number)).Select(each => Place(each, root)));
        }
        return answer!;
    }

    /// <summary>1 つの窓で続けて行う。断られるか、効いたことを確かめられなければ、そこで止まり、済んだ分の応答を添えて断る。</summary>
    public object Batch(string owner, string who, string id, int number, JsonElement steps)
    {
        var due = Environment.TickCount64 + Whole;
        var results = new JsonArray();
        foreach (var given in steps.EnumerateArray())
        {
            var step = results.Count + 1;
            try
            {
                var action = given.GetProperty("action").GetString()!;
                var answer = Use(owner, who, id, number, action, given, due);
                answer["action"] = action;
                results.Add(answer);
                // 効いていない操作の後を、効いたものとして進めない。scroll と wheel は、端まで来ていれば動かない。
                if (step < steps.GetArrayLength() && action is not ("scroll" or "wheel") && answer.TryGetPropertyValue("confirmed", out var confirmed) && !confirmed!.GetValue<bool>())
                    throw new Refused("unconfirmed", outcome: Outcome.Unknown);
            }
            catch (Exception error)
            {
                var refused = error as Refused ?? new Refused("failed", new { detail = error.Message }, Outcome.Unknown);
                var more = JsonSerializer.SerializeToNode(refused.More)!.AsObject();
                (more["step"], more["results"]) = (step, results);
                throw new Refused(refused.Message, more, refused.Outcome);
            }
        }
        return new { results };
    }

    /// <summary>行っている途中の処理と、本人の答えを待つ attach をすべて止め、1 回だけの許可も取り消す。前からの担当は残す。</summary>
    public void Halt()
    {
        lock (gate)
        {
            halt.Cancel();
            halt = new();
            permits.Withdraw();
            foreach (var seat in seats.Values)
                seat.Stop();
        }
    }

    /// <summary>今使っている会話（present）にないものと、なくなった窓の担当を外す。確認待ちは、終わった会話（known にないもの）の分だけを消す。</summary>
    public void Keep(HashSet<string> present, HashSet<string> known)
    {
        bool held;
        lock (gate)
            held = seats.Count > 0;
        if (held)
            Look();
        lock (gate)
            foreach (var owner in seats.Keys.Where(each => !present.Contains(each)).ToList())
            {
                Leave(owner);
                Moved();
            }
        lock (gate)
            permits.Keep(known, [.. windows.Select(each => each.Number)]);
    }

    void Leave(string owner)
    {
        seats[owner].Stop();
        seats.Remove(owner);
    }

    CancellationToken Halted()
    {
        lock (gate)
            return halt.Token;
    }

    (Window, Doer) Own(string owner, int number)
    {
        var window = Find(number);
        var root = Root(window);
        lock (gate)
            return !connected() ? throw new Refused("stopped") : seats.TryGetValue(owner, out var seat) && seat.Held.Contains(root.Number) ? (window, seat.At(window.Screen)) : throw new Refused("window");
    }

    string? Holder(Window window)
    {
        lock (gate)
            return seats.FirstOrDefault(each => each.Value.Held.Contains(window.Number)).Key;
    }

    Window Find(int number)
    {
        var found = Look().FirstOrDefault(each => each.Number == number);
        lock (gate)
            return found ?? throw new Refused(number <= count ? "gone" : "window");
    }

    /// <summary>許可していないアプリは、名前だけを伝える。題名などは、読む許可があるときだけ。</summary>
    object Describe(Window window, string owner)
    {
        var holder = Holder(window);
        var held = holder is null ? null : holder == owner ? "self" : "other";
        var (number, app, onBack) = (window.Number, window.App.Name, window.Screen == back);
        var permission = Permission(window);
        if (window.App.Closed || permits.Of(window.App) < Level.Read)
            return new { window = number, app, back = onBack, permission, held };
        var sight = window.Sight;
        return new
        {
            window = number, app, back = onBack, permission, held, title = sight.Title, width = sight.Width, height = sight.Height, scale = sight.Scale, hidden = sight.Hidden,
            x = sight.Display is null ? (int?)null : sight.X, y = sight.Display is null ? (int?)null : sight.Y, display = sight.Display,
            related = held != "self" ? null : Under(window).Select(each => Place(each, window)),
        };
    }

    string Permission(Window window) => window.App.Closed ? "closed" : permits.Of(window.App).ToString().ToLowerInvariant();

    /// <summary>作業役に渡す窓。部品として調べてよいのは、この窓と、そこから開いた窓。担当と同じ基準（Line）で決め、ほかのアプリの窓は入らない。</summary>
    Target Aim(Window window) => new(window.Sight.Identity.Handle, [.. Look().Where(each => Line(each).Any(one => one.Number == window.Number)).Select(each => each.Sight.Identity.Handle)],
                                     [.. Line(window).Skip(1).Select(each => each.Sight.Identity.Handle)]);

    /// <summary>この窓から開いた窓。</summary>
    List<Window> Under(Window root) => [.. Look().Where(each => each.Number != root.Number && Root(each).Number == root.Number)];

    /// <summary>窓から開いた窓の、会話に返す形。root は大元の窓。</summary>
    static object Place(Window window, Window root)
    {
        var (sight, frame) = (window.Sight, root.Sight.Frame);
        return new { window = window.Number, title = sight.Title, x = sight.X - frame.X, y = sight.Y - frame.Y, width = sight.Width, height = sight.Height };
    }

    /// <summary>今ある窓を調べ直し、番号の順に返す。なくなった窓は、担当からも外す。</summary>
    List<Window> Look()
    {
        using var one = looking.EnterScope();
        var found = screens.SelectMany(screen => screen.Look().Select(sight => (screen, sight))).ToList();
        lock (gate)
        {
            // ストアアプリの枠では、中身が替われば別の窓とみなす。
            var old = windows.ToDictionary(each => (each.Screen, each.Sight.Identity, each.Sight.Inside), each => each.Number);
            windows = [.. found.Select(each => new Window(old.TryGetValue((each.screen, each.sight.Identity, each.sight.Inside), out var number) ? number : ++count, each.screen, each.sight))];
            foreach (var (owner, seat) in seats.ToList())
                if (seat.Held.RemoveWhere(number => windows.All(each => each.Number != number)) > 0)
                {
                    if (seat.Held.Count == 0)
                        Leave(owner);
                    Moved();
                }
            return [.. windows.OrderBy(each => each.Number)];
        }
    }

    /// <summary>同じアプリの中で、この窓を開いた大元の窓。なければ、その窓自身。</summary>
    Window Root(Window window) => Line(window)[^1];

    /// <summary>この窓、それを開いた窓、と大元まで順に並べたもの。同じアプリの窓だけ。関係の残らない窓は、同じスレッドの一番手前の窓が開いたとみなす。</summary>
    List<Window> Line(Window window)
    {
        lock (gate)
        {
            var mine = windows.Where(each => each.Screen == window.Screen && each.Sight.Inside == window.Sight.Inside).ToList();
            List<Window> line = [window];
            IEnumerable<Window> Owners(Window of) => of.Sight.Owners.Select(owner => mine.FirstOrDefault(each => each.Sight.Identity.Handle == owner)).OfType<Window>();
            if (window.Sight.Loose && !Owners(window).Any() && mine.FirstOrDefault(each => each.Sight.Identity.Thread == window.Sight.Identity.Thread && !each.Sight.Loose) is { } front)
                line.Add(front);
            line.AddRange(Owners(line[^1]));
            return line;
        }
    }
}
