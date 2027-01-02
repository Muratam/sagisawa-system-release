using System.Text.Json;

namespace ComputerUse;

/// <summary>窓の担当。どの会話が、どの窓を使えるか。</summary>
sealed partial class Desk
{
    /// <summary>1 つの会話の担当。Who はユーザーに見せる会話の名前。Held は窓の番号と、そのアプリ（App.Key）で、その窓から開いた窓（メニューやダイアログ）も扱える。作業役は、画面ごとに 1 つ。</summary>
    sealed class Seat
    {
        readonly Dictionary<IScreen, Doer> workers = [];

        public string Who = "";
        public Dictionary<int, string> Held { get; } = [];
        public Doer At(IScreen screen) => workers.TryGetValue(screen, out var found) ? found : workers[screen] = screen.Worker();

        /// <summary>途中の処理が終わるのを待ってから行う。待ちきれなければ断る（busy）。</summary>
        public Func<T> After<T>(Func<T> work) => workers.Values.Aggregate(work, (inner, worker) => () => worker.InTurn(inner));

        /// <summary>途中の処理も止める。次に使うときは、新しい作業役になる。</summary>
        public void Stop()
        {
            foreach (var worker in workers.Values)
                worker.Dispose();
            workers.Clear();
        }
    }

    /// <summary>
    /// ユーザーが、窓の担当を会話 to に変える。null なら、どの会話のものでもなくす。1 つでも使えない窓があれば、どれも変えない。アプリの許可は変えず、会話が使うときに尋ねる。
    /// 前の会話は、途中の操作を止めてから外す。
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
                    Drop(old, [window.Number]);
                }
                if (to is var (owner, who))
                    Take(owner, who, window.Number);
            }
    }

    /// <summary>未割当の窓を担当する。target は一覧の番号（Id）。もう担当していれば、そのまま返す。アプリの許可は、ここでは尋ねない。</summary>
    public object Attach(string owner, string who, string id, string target)
    {
        var halted = Halted();
        Window Seek() => Look().FirstOrDefault(each => Id(each) == target) is { } found ? Root(found) : throw new Refused("gone");
        var window = Seek();
        if (window.App.Closed)
            throw new Refused("closed", new { app = window.App.Name });
        bool Mine() => Holder(window) is { } holder && (holder == owner ? true : throw new Refused("held"));
        if (!Mine())
        {
            permits.LookUp("attach", target, [(Texts.WindowTarget, target)], owner, who, id, [(Texts.WindowTitle, window.Sight.Title)], window.App, Id(window));
            window = Seek();  // 調べてから変わったかもしれない。
            lock (gate)
            {
                if (halted.IsCancellationRequested || !connected())  // すでに会話には断っている。担当だけを残さない。
                    throw new Refused("stopped");
                if (!Mine())
                    Take(owner, who, window.Number);
            }
        }
        return Describe(window, owner);
    }

    /// <summary>担当する窓を、会話 to に渡す。null ならユーザーに戻す。1 つでも担当していない窓があれば、どれも渡さない。途中の操作は、終わるのを待つ。</summary>
    public object Handover(string owner, int[] numbers, (string Owner, string Who)? to)
    {
        if (to?.Owner == owner)
            throw new Refused("self");
        foreach (var number in numbers)
            Find(number);
        Seat Mine() => seats.TryGetValue(owner, out var seat) && numbers.All(seat.Held.ContainsKey) ? seat : throw new Refused("window");
        Func<object> give;
        lock (gate)
            give = Mine().After<object>(() =>
            {
                lock (gate)
                {
                    Mine().Stop();
                    Drop(owner, numbers);
                    if (to is var (next, who))
                        foreach (var number in numbers)
                            Take(next, who, number);
                }
                return new { to = to?.Who, windows = numbers.Distinct().Select(number => new { window = number }) };
            });
        return give();
    }

    /// <summary>担当する窓に、閉じるよう頼む。アプリを変えるので、操作の許可が要る。保存の確認などが出て閉じなければ、開いた窓を添えて断る。</summary>
    public object Close(string owner, string who, string id, int number)
    {
        var answer = Use(owner, who, id, number, "close", JsonSerializer.SerializeToElement(new { }));
        return answer.ContainsKey("closed") ? new { window = number } : throw new Refused("leaving", new { opened = answer["opened"] });
    }

    /// <summary>担当に加える。gate を取ってから呼ぶ。</summary>
    void Take(string owner, string who, int number)
    {
        if (!seats.TryGetValue(owner, out var seat))
            seats[owner] = seat = new();
        seat.Who = who;
        if (!seat.Held.TryAdd(number, windows.FirstOrDefault(each => each.Number == number)?.App.Key ?? ""))
            return;
        permits.Forget(target => target == Id(number));  // もう未割当ではない。
        Moved();
    }

    /// <summary>
    /// 担当から外す。どの理由で外れるときも、ここを通る。ほかの会話に移すときは、先に Seat.Stop で途中の操作を止め、部品の番号（ref）も使えなくする。
    /// もう窓を担当していないアプリについて尋ねていたことは消す。ただし away（会話が動いているかを確かめられない）なら、戻ったときに答えを使えるように残す。gate を取ってから呼ぶ。
    /// </summary>
    void Drop(string owner, IEnumerable<int> numbers, bool away = false)
    {
        var seat = seats[owner];
        var left = new HashSet<string>();
        foreach (var number in numbers)
            if (seat.Held.Remove(number, out var app))
                left.Add(app);
        if (!away)
            foreach (var app in left.Except(seat.Held.Values))
                permits.Withdraw(owner, app);
        if (seat.Held.Count == 0)
        {
            seat.Stop();
            seats.Remove(owner);
        }
        Moved();
    }

    void Moved()
    {
        Moves++;
        Changed?.Invoke();
    }

    /// <summary>今使っている会話（present）にないものと、なくなった窓の担当を外す。確認待ちは、終わった会話（known にないもの）の分だけを消す。</summary>
    public void Keep(HashSet<string> present, HashSet<string> known)
    {
        bool held;
        lock (gate)
            held = seats.Count > 0;
        if (held || permits.Attaching)
            Look();
        lock (gate)
            foreach (var owner in seats.Keys.Where(each => !present.Contains(each)).ToList())
                Drop(owner, [.. seats[owner].Held.Keys], away: known.Contains(owner));
        permits.Keep(known);
    }

    (Window, Doer) Own(string owner, int number)
    {
        var window = Find(number);
        var root = Root(window);
        lock (gate)
            return !connected() ? throw new Refused("stopped") : seats.TryGetValue(owner, out var seat) && seat.Held.ContainsKey(root.Number) ? (window, seat.At(window.Screen)) : throw new Refused("window");
    }

    string? Holder(Window window)
    {
        lock (gate)
            return seats.FirstOrDefault(each => each.Value.Held.ContainsKey(window.Number)).Key;
    }

    /// <summary>担当の会話の、電文での形。なければ null。</summary>
    object? Held(Window window)
    {
        lock (gate)
            return Holder(window) is { } owner ? new { owner, who = seats[owner].Who } : null;
    }
}
