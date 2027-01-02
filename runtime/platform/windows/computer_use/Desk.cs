using System.Text.Json;
using System.Text.Json.Nodes;

namespace ComputerUse;

/// <summary>窓の一覧と、窓の中を見ることと操作。担当は Seats.cs、アプリの起動は Opening.cs に分ける。会話からの要求は、どれもここで担当と許可を確かめてから、作業役に渡す。ユーザーの画面と Child Session の窓を、同じに扱う。connected は、ユーザーが接続しているか。starts は、この起動が何回目か。</summary>
sealed partial class Desk(Permits permits, Func<bool> connected, ChildSession childSession, int starts)
{
    /// <summary>Number は会話に渡す番号。起動し直した後も、別の窓に使い回さない。会話が前の番号で頼んでも、別の窓を扱わせないため。</summary>
    sealed record Window(int Number, IScreen Screen, Sight Sight)
    {
        public App App => Sight.App;
    }

    const int Whole = 40000;  // 1 つの要求の全体の期限（ミリ秒）。残りが次の処理の期限（Doer.Within）に足りなければ始めないので、必ずこの中で終わる。ランタイムが待つ時間（runtime/computer_use/__init__.py）より短くする。

    readonly IScreen[] screens = [new Here(), childSession];
    readonly Lock looking = new();  // 窓を調べ直すのは 1 つずつ。古い結果で、新しい窓を消さない。
    readonly Lock gate = new();  // 下の 4 つを守る。
    List<Window> windows = [];  // 今ある窓。画面ごとに、手前から順
    int count = starts * 100_000;  // 最後に付けた番号。1 回の起動で、これだけの窓は開かない。
    readonly Dictionary<string, Seat> seats = [];  // 会話 → 担当
    CancellationTokenSource halt = new();  // 停止のたびに取り替える。
    readonly string pin = Guid.NewGuid().ToString("N")[..8];  // この起動の印。ユーザーの画面が前の起動の番号を送っても、別の窓に使わない。

    /// <summary>担当が変わった回数。</summary>
    public int Moves { get; private set; }

    /// <summary>Moves が増えた。gate の中で起きるので、受ける側はすぐに戻る。</summary>
    public event Action? Changed;

    /// <summary>これから行う操作の位置と種類を、heard に渡す。Child Session の窓なら真を添える。</summary>
    public void Watch(Action<bool, Mark> heard)
    {
        foreach (var screen in screens)
            screen.Marked += mark => heard(screen == childSession, mark);
    }

    /// <summary>会話に返す一覧。all でなければ、その会話が担当する窓だけで、ユーザーの許可は要らない。all なら、未割当の窓に、担当する（Attach）ときの番号 target を付ける。</summary>
    public object List(string owner, string who, string id, bool all)
    {
        if (all)
            permits.LookUp("app_list", new { }, [], owner, who, id);
        var roots = Look().Where(each => Root(each).Number == each.Number && (all || Holder(each) == owner)).ToList();
        return new { apps = roots.Select(each => all ? Marked(each, owner) : Describe(each, owner)), child_session = childSession.State };
    }

    object Marked(Window window, string owner)
    {
        var found = JsonSerializer.SerializeToNode(Describe(window, owner))!;
        found["target"] = window.App.Closed || Holder(window) is not null ? null : Id(window);
        return found;
    }

    string Id(Window window) => Id(window.Number);
    string Id(int number) => $"{pin}-{number}";

    /// <summary>ユーザーの画面に見せる一覧。会話に返すもの（List）と違い、許可していないアプリの題名も、どの会話が担当しているかも、アプリのアイコンも入る。</summary>
    public object Survey()
    {
        var roots = Look().Where(each => Root(each).Number == each.Number).ToList();
        var icons = roots.Select(each => each.Sight.Inside is { } program ? Icons.Of(program.Process) : null).ToList();  // ファイルを読むので、gate の外で済ませる。
        return new
        {
            apps = roots.Zip(icons, (each, icon) => new
            {
                window = Id(each), app_id = each.App.Id, name = each.App.Name, origin = each.App.Origin, title = each.Sight.Title, child_session = each.Screen == childSession, permission = Permission(each), hidden = each.Sight.Hidden,
                holder = Held(each), icon,
            }).ToList(),
        };
    }

    /// <summary>許可を決めたアプリのアイコン。分かったものだけを返す。Key だけでは実行ファイルの場所が分からないものは、開いている窓、入っているアプリの順に探す。</summary>
    public object Pictures()
    {
        const int Most = 10000;  // 入っているアプリを調べる時間（ミリ秒）。画面が待つ時間（webui/core/api.ts の GET_MS）と、ランタイムが待つ時間（runtime/computer_use/connection.py の _MANAGE）より短くする。
        var due = Environment.TickCount64 + Most;
        var found = permits.Decisions.Apps.Keys.DistinctBy(App.IdOf).ToDictionary(key => key, key => Catalog.Logo(key) ?? (App.PathOf(key) is { } path ? Icons.At(path) : null));
        void Fill(Func<string, byte[]?> find)
        {
            foreach (var key in found.Keys.Where(key => found[key] is null).ToList())
                found[key] = find(key);
        }
        var open = Look();
        Fill(key => open.FirstOrDefault(each => each.App.Key == key)?.Sight.Inside is { } program ? Icons.Of(program.Process) : null);
        if (found.ContainsValue(null))
            try
            {
                var all = Catalog.List(due);
                Fill(key => all.Where(each => each.App.Key == key).OrderBy(each => each.Arguments != "").FirstOrDefault()?.Icon());
            }
            catch (Refused) { }  // 間に合わなかった。ほかの分だけを返す。
        return new { apps = found.Where(each => each.Value is not null).Select(each => new { app_id = App.IdOf(each.Key), icon = each.Value }).ToList() };
    }

    /// <summary>番号の窓と、Child Session のものか。past があれば、番号ではなく、その窓そのものを探す。なければ null。担当も許可も確かめない。配信（Streams.cs）が使う。</summary>
    public (Sight, bool, int)? Seen(long number, Known? past) =>
        Look().FirstOrDefault(each => past is null ? each.Number == number : (each.Sight.Identity, each.Sight.Inside, each.Screen == childSession) == (past.Identity, past.Inside, past.ChildSession)) is { } found
            ? (found.Sight, found.Screen == childSession, found.Number) : null;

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
        var acting = Elements.Acts.Contains(operation) || Elements.Touches.Contains(operation);
        var needs = acting ? Level.Operate : Level.Read;
        var (window, _) = Own(owner, number);  // 順番を待つ間に、変わったかもしれない。
        if (operation == "wait" && new Given(given).Text("until") == "allowed")
            return Answered(owner, who, id, number, Math.Min(Environment.TickCount64 + new Given(given).Number("timeout_ms", Given.Wait), due));
        permits.Need(window.App, needs, owner, who, id);
        if (Elements.Touches.Contains(operation) && window.Screen != childSession)
            throw new Refused("own_screen");
        if (Environment.TickCount64 + worker.Within(operation, given) > due)
            throw new Refused("late");
        var before = acting ? Under(Root(window)).Select(each => each.Number).ToHashSet() : [];
        JsonObject? answer = null;
        Refused? failure = null;
        try
        {
            answer = JsonObject.Create(worker.Ask(operation, Aim(window), given));
        }
        catch (Refused refused)
        {
            failure = refused;
        }
        try
        {
            // 待つ間に窓が替わったか、ユーザーが許可を取り消したら、結果を渡さない。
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
        if (operation == "wait")
            return About(window, owner, answer!);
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
        return new { window = number, results };
    }

    /// <summary>行っている途中の処理と、ユーザーの答えを待つ起動をすべて止める。前からの担当は残す。</summary>
    public void Halt()
    {
        lock (gate)
        {
            halt.Cancel();
            halt = new();
            foreach (var seat in seats.Values)
                seat.Stop();
        }
    }

    CancellationToken Halted()
    {
        lock (gate)
            return halt.Token;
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
        var (number, app_id, name, child_session) = (window.Number, window.App.Id, window.App.Name, window.Screen == childSession);
        var (permission, holder) = (Permission(window), Held(window));
        if (window.App.Closed || permits.Of(window.App) < Level.Read)
            return new { window = number, app_id, name, child_session, permission, holder };
        var sight = window.Sight;
        return new
        {
            window = number, app_id, name, child_session, permission, holder, title = sight.Title, width = sight.Width, height = sight.Height, scale = sight.Scale, hidden = sight.Hidden,
            x = sight.Display is null ? (int?)null : sight.X, y = sight.Display is null ? (int?)null : sight.Y, display = sight.Display,
            related = Holder(window) != owner ? null : Under(window).Select(each => Place(each, window)),
        };
    }

    string Permission(Window window) => Permission(window.App);

    string Permission(App app) => app.Closed ? "closed" : permits.Of(app).ToString().ToLowerInvariant();

    /// <summary>wait の応答。窓の今の姿に、見つけた部品を加える。</summary>
    JsonObject About(Window window, string owner, JsonObject found)
    {
        var answer = JsonSerializer.SerializeToNode(Describe(window, owner))!.AsObject();
        foreach (var (name, value) in found)
            answer[name] = value?.DeepClone();
        return answer;
    }

    /// <summary>前に断った許可への、ユーザーの答えを待つ。新しくは尋ねない。</summary>
    JsonObject Answered(string owner, string who, string id, int number, long due)
    {
        for (var halted = Halted(); ; Thread.Sleep(200))
        {
            var (window, _) = Own(owner, number);
            if (halted.IsCancellationRequested)
                throw new Refused("stopped");
            if (!permits.Requests.Any(each => (each.Owner, each.App.Key) == (owner, window.App.Key)))
            {
                if (permits.Of(window.App) is not Level.Ask and var now)
                    permits.Need(window.App, now == Level.Deny ? Level.Read : now, owner, who, id);  // 断られていれば断る。会話が答えを知ったことも、ここで残る。
                return About(window, owner, []);
            }
            if (Environment.TickCount64 >= due)
                throw new Refused("timeout");
        }
    }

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
                if (seat.Held.Keys.Where(number => windows.All(each => each.Number != number)).ToList() is { Count: > 0 } gone)
                    Drop(owner, gone);
            Adopt();
            permits.Forget(target => windows.All(each => Id(each) != target));
            return [.. windows.OrderBy(each => each.Number)];
        }
    }

    /// <summary>同じアプリの中で、この窓を開いた大元の窓。なければ、その窓自身。</summary>
    Window Root(Window window) => Line(window)[^1];

    /// <summary>この窓、それを開いた窓、と大元まで順に並べたもの。同じアプリの窓だけ。関係の残らない窓で、開いた窓が分からなければ、同じスレッドの一番手前の窓が開いたとみなす。</summary>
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
