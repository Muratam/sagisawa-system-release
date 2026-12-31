using System.Text.Json;
using System.Text.Json.Serialization;

namespace ComputerUse;

/// <summary>アプリの許可の段階。弱い順で、Operate は Read を含む。Ask は決めていないアプリの扱いだけに使う。電文では小文字で書く。</summary>
[JsonConverter(typeof(LevelNames))]
enum Level { Deny, Ask, Read, Operate }

sealed class LevelNames() : JsonStringEnumConverter<Level>(JsonNamingPolicy.CamelCase);

/// <summary>本人が決めた 1 つのアプリの許可。</summary>
sealed record Permit(string Name, string Origin, Level Level);

/// <summary>保存する形。中身はここだけが知り、ランタイムは預かるだけ。Newcomer は決めていないアプリの扱いで、Ask か Read。</summary>
sealed record Decisions(Level Newcomer, Dictionary<string, Permit> Apps);

/// <summary>本人に尋ねていること。Owner は会話、Who は本人に見せるその名前、Needs は必要な段階。</summary>
sealed record Request(string Owner, string Who, App App, Level Needs);

/// <summary>1 つの操作について本人に尋ねていること。Answer は本人の答えで、まだなら null。Until を過ぎた答えは効かない。</summary>
sealed record Confirm(string Owner, string Who, App App, int Window, Important Important, bool? Answer = null, long Until = long.MaxValue)
{
    public bool Same(Confirm other) => (Owner, Window, Important.Print) == (other.Owner, other.Window, other.Important.Print);
}

/// <summary>
/// アプリごとの許可と、取り消せない操作の 1 回だけの許可。変えるのは許可の画面（PermitForm.cs）だけで、会話からの要求では変わらない。
/// アプリの許可は、使える会話のすべてに共通で、次回も残る。1 回だけの許可は保存しない。
/// </summary>
sealed class Permits(Decisions? saved, Action<Decisions> save)
{
    const int Valid = 10 * 60 * 1000;  // 1 つの操作への答えが効く時間（ミリ秒）

    readonly object gate = new();
    Decisions decisions = saved ?? new(Level.Ask, []);
    List<Request> requests = [];
    List<Confirm> confirms = [];

    /// <summary>許可か、尋ねていることが変わった。変わらなければ起きない（起きるたびに画面を作り直すので、本人が読む途中で位置が戻る）。どのスレッドからも起きる。</summary>
    public event Action? Changed;

    public Decisions Decisions { get { lock (gate) return decisions; } }
    public IReadOnlyList<Request> Requests { get { lock (gate) return requests; } }

    public IReadOnlyList<Confirm> Confirms { get { lock (gate) return confirms = [.. confirms.Where(each => each.Until > Environment.TickCount64)]; } }

    public Level Of(App app)
    {
        lock (gate)
            return app.Closed ? Level.Deny : decisions.Apps.TryGetValue(app.Key, out var found) ? found.Level : decisions.Newcomer;
    }

    /// <summary>needs までの許可がなく、本人が断ってもいない。</summary>
    bool Lacks(App app, Level needs) => Of(app) is not Level.Deny and var now && now < needs;

    /// <summary>needs までの許可がなければ断る。本人が断っていなければ尋ね、wait ミリ秒まで答えを待つ。halted になれば、待つのをやめて断る。</summary>
    public void Need(App app, Level needs, string owner, string who, int wait = 0, CancellationToken halted = default)
    {
        if (app.Closed)
            throw new Refused("closed", new { app = app.Name });
        bool Mine(Request each) => (each.Owner, each.App.Key) == (owner, app.Key);
        if (Lacks(app, needs))
        {
            bool asked;
            lock (gate)
                if (!(asked = requests.Any(each => Mine(each) && each.Needs >= needs)))
                    requests = [.. requests.Where(each => !Mine(each)), new(owner, who, app, needs)];
            if (!asked)
                Changed?.Invoke();
        }
        using var wake = halted.Register(() => { lock (gate) Monitor.PulseAll(gate); });
        var due = Environment.TickCount64 + wait;
        lock (gate)
            while (!halted.IsCancellationRequested && Lacks(app, needs) && requests.Any(Mine) && due - Environment.TickCount64 is > 0 and var left)
                Monitor.Wait(gate, (int)left);
        if (halted.IsCancellationRequested)
            throw new Refused("stopped");
        lock (gate)
            if (Of(app) is var now && now < needs)
                throw new Refused(now == Level.Deny ? "denied_app" : now == Level.Read && !requests.Any(Mine) ? "read_only" : "permission", new { app = app.Name, needs });
    }

    /// <summary>1 回だけの許可を使い切る。まだなければ、本人に尋ねて断る。結果が分からなくても、同じ許可で 2 回は行わない。</summary>
    public void Spend(Confirm wanted)
    {
        bool? answer;
        bool asked;
        lock (gate)
        {
            var found = Confirms.FirstOrDefault(wanted.Same);
            answer = found?.Answer;
            asked = found is not null && answer != true;
            if (answer == true)
                confirms = [.. confirms.Where(each => each != found)];
            else if (found is null)  // 1 つの窓で尋ねるのは、最後の 1 つだけ。
                confirms = [.. confirms.Where(each => (each.Owner, each.Window) != (wanted.Owner, wanted.Window)), wanted];
        }
        if (!asked)
            Changed?.Invoke();
        if (answer != true)
            throw new Refused(answer == false ? "declined" : "confirm", new { app = wanted.App.Name, action = new { operation = wanted.Important.Operation, name = wanted.Important.Name, title = wanted.Important.Title, final = wanted.Important.Final } });
    }

    /// <summary>1 つの操作への本人の答え。尋ね直していれば、前の分への答えは効かない。</summary>
    public void Answer(Confirm asked, bool answer)
    {
        lock (gate)
            confirms = [.. Confirms.Select(each => each.Same(asked) ? each with { Answer = answer, Until = Environment.TickCount64 + Valid } : each)];
        Changed?.Invoke();
    }

    /// <summary>1 つの操作について尋ねていることと、その答えを消す。owner があれば、その会話の分だけ。</summary>
    public void Withdraw(string? owner = null)
    {
        lock (gate)
        {
            var before = confirms.Count;
            confirms = [.. confirms.Where(each => owner is not null && each.Owner != owner)];
            if (confirms.Count == before)
                return;
        }
        Changed?.Invoke();
    }

    /// <summary>本人の答え。permit が null なら、決めていない状態に戻す。このアプリについて尋ねていたことは、どれも済む。</summary>
    public void Decide(string key, Permit? permit)
    {
        Change(old =>
        {
            var apps = new Dictionary<string, Permit>(old.Apps);
            apps.Remove(key);
            if (permit is not null)
                apps[key] = permit;
            return old with { Apps = apps };
        }, key);
    }

    public void Welcome(Level newcomer) => Change(old => old with { Newcomer = newcomer });

    void Change(Func<Decisions, Decisions> change, string? answered = null)
    {
        lock (gate)
        {
            decisions = change(decisions);
            requests = [.. requests.Where(each => each.App.Key != answered && Lacks(each.App, each.Needs))];
            confirms = [.. confirms.Where(each => Of(each.App) == Level.Operate)];
            Monitor.PulseAll(gate);
            save(decisions);
        }
        Changed?.Invoke();
    }

    /// <summary>終わった会話の分と、閉じた窓の分を消す。</summary>
    public void Keep(HashSet<string> owners, HashSet<int> windows)
    {
        lock (gate)
        {
            var before = requests.Count + confirms.Count;
            requests = [.. requests.Where(each => owners.Contains(each.Owner))];
            confirms = [.. confirms.Where(each => owners.Contains(each.Owner) && windows.Contains(each.Window) && each.Until > Environment.TickCount64)];
            if (requests.Count + confirms.Count == before)
                return;
            Monitor.PulseAll(gate);
        }
        Changed?.Invoke();
    }
}
