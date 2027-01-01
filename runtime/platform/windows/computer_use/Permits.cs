using System.Security.Cryptography;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace ComputerUse;

/// <summary>アプリの許可の段階。弱い順で、Operate は Read を含む。Ask は決めていないアプリの扱いだけに使う。電文では小文字で書く。</summary>
[JsonConverter(typeof(LevelNames))]
enum Level { Deny, Ask, Read, Operate }

sealed class LevelNames() : JsonStringEnumConverter<Level>(JsonNamingPolicy.CamelCase);

/// <summary>本人が決めた 1 つのアプリの許可。</summary>
sealed record Permit(string Name, string Origin, Level Level);

/// <summary>
/// 保存する形。中身はここだけが知り、ランタイムは預かるだけ。Newcomer は決めていないアプリの扱いで、Ask か Read。
/// Requests と Answers は、尋ねていることと届けていない答えで、保存するときだけ入る。
/// </summary>
sealed record Decisions(Level Newcomer, Dictionary<string, Permit> Apps, List<Request>? Requests = null, List<Answered>? Answers = null);

/// <summary>本人に尋ねていること。Owner は会話、Who は本人に見せるその名前、Needs は必要な段階。Id は、答えを会話に届けるための番号で、届けられなければ空。</summary>
sealed record Request(string Owner, string Who, App App, Level Needs, string Id = "");

/// <summary>1 つの操作について本人に尋ねていること。Id は Request と同じ。Answer は本人の答えで、まだなら null。Until を過ぎた答えは効かない。</summary>
sealed record Confirm(string Owner, string Who, App App, int Window, Important Important, string Id = "", bool? Answer = null, long Until = long.MaxValue)
{
    public bool Same(Confirm other) => (Owner, Window, Important.Print) == (other.Owner, other.Window, other.Important.Print);
}

/// <summary>番号のある依頼への本人の答え。会話が、要求への応答で結果を知るまで残す。App は Key。Once なら 1 つの操作への答え。</summary>
sealed record Answered(string Id, string Owner, string App, Level Needs, bool Allowed, bool Once);

/// <summary>配信のために読む許可を待っている、窓のソース 1 つ。Id はその番号。1 つのアプリの窓をいくつも頼めるので、Request とは別に持つ。App は Key。保存はしない。窓の番号が、起動し直すと変わるため。</summary>
sealed record Stake(string Id, string Owner, string App);

/// <summary>ランタイムに知らせる、番号のある依頼。Result は "allowed" か "denied" で、まだ答えがなければ null。</summary>
sealed record Asked(string Request, string Owner, string? Result);

/// <summary>
/// 本人の画面に見せる、尋ねていること 1 つ。Id は会話・対象・内容で決まる。Revision は見せる中身の全部と照合用の値の印で、変わっていれば、許可は受けない。
/// Requests は、答えを会話に届けるための番号の全部。Choices は今できる答え。Answer が once なら、許可したがまだ使われていない。Seconds は、その許可が切れるまでの秒数。
/// </summary>
sealed record Ask(string Id, string Revision, string Owner, string Who, string[] Requests, string App, string Origin, string Needs, string[] Choices, string? Answer, long? Seconds, Content? Content);
sealed record Content(string Action, bool Final, string Title, string Text, List<Field> Fields, int Omitted, bool Cut);

/// <summary>
/// アプリごとの許可と、取り消せない操作の 1 回だけの許可。変えるのは本人の画面からの管理（Manage.cs）だけで、会話からの要求では変わらない。
/// アプリの許可は、使える会話のすべてに共通で、次回も残る。1 回だけの許可は保存しない。
/// </summary>
sealed class Permits(Decisions? saved, Action<Decisions, List<Asked>> save)
{
    const int Valid = 10 * 60 * 1000;  // 1 つの操作への答えが効く時間（ミリ秒）

    readonly object gate = new();
    Decisions decisions = new(saved?.Newcomer ?? Level.Ask, saved?.Apps ?? []);
    List<Request> requests = saved?.Requests ?? [];
    List<Confirm> confirms = [];
    List<Stake> stakes = [];
    readonly List<Answered> answers = [.. (saved?.Answers ?? []).Where(each => !each.Once)];  // 1 回だけの許可は、起動し直すと使えない。
    readonly HashSet<string> settled = [];  // 本人が答えて消えた Ask の Id。後から届いた答えに、回答済みと伝える。尋ね直したら除く。
    List<string> order = [];  // 尋ねた順の、Ask の Id

    /// <summary>許可か、尋ねていることが変わった。どのスレッドからも起きる。受ける側はすぐに戻る。</summary>
    public event Action? Changed;

    public Decisions Decisions { get { lock (gate) return decisions; } }
    public IReadOnlyList<Request> Requests { get { lock (gate) return requests; } }

    public IReadOnlyList<Confirm> Confirms { get { lock (gate) return [.. confirms.Where(each => each.Until > Environment.TickCount64)]; } }

    /// <summary>許可の設定が変わった回数。</summary>
    public int Edits { get; private set; }

    /// <summary>本人の画面に見せる、尋ねていることの全部。古い順。断った操作は含めない。</summary>
    public List<Ask> Asks { get { lock (gate) return [.. requests.Select(Show).Concat(Confirms.Where(each => each.Answer != false).Select(Show)).OrderBy(each => order.IndexOf(each.Id) is >= 0 and var at ? at : int.MaxValue)]; } }

    static string Mark(params object?[] parts) => Convert.ToHexStringLower(SHA256.HashData(JsonSerializer.SerializeToUtf8Bytes(parts)))[..16];

    static string Name(Request request) => Mark(request.Owner, request.App.Key);

    static Ask Seal(Ask ask, string print = "") => ask with { Revision = Mark(ask with { Requests = [], Seconds = null }, print) };

    Ask Show(Request request) => Seal(new(Name(request), "", request.Owner, request.Who, [.. new[] { request.Id }.Where(each => each != ""), .. stakes.Where(each => Waits(each, request)).Select(each => each.Id)], request.App.Name, request.App.Origin,
        request.Needs.ToString().ToLowerInvariant(), ["deny", "read", "operate"], null, null, null));  // 操作の依頼でも、読み取りだけを残せるようにする。断ると、読み取りの許可も消える。

    static Ask Show(Confirm confirm)
    {
        var (act, granted) = (confirm.Important, confirm.Answer == true);
        return Seal(new(Mark(confirm.Owner, confirm.Window, act.Print), "", confirm.Owner, confirm.Who, confirm.Id == "" ? [] : [confirm.Id], confirm.App.Name, confirm.App.Origin, "act", granted ? ["deny"] : ["deny", "once"],
            granted ? "once" : null, granted ? (confirm.Until - Environment.TickCount64) / 1000 : null, new(Texts.Act(act), act.Final, act.Title, act.Text, act.Fields, act.Omitted, act.Cut)), act.Print);
    }

    /// <summary>本人の画面からの答え。許可は、見せた中身のままのときだけ受ける。断るのは、中身が変わっていても、許可した後でも、使われる前なら受ける。</summary>
    public void Answer(string id, string revision, string answer)
    {
        lock (gate)  // 2 つの画面から同時に届いても、先の 1 つだけが効く。
        {
            var request = requests.FirstOrDefault(each => Name(each) == id);
            var confirm = Confirms.FirstOrDefault(each => each.Answer != false && Show(each).Id == id);
            if ((request is not null ? Show(request) : confirm is not null ? Show(confirm) : null) is not { } ask)
                throw new Refused(settled.Contains(id) ? "answered" : "gone");
            if (answer != "deny")
            {
                if (ask.Answer is not null)
                    throw new Refused("answered");
                if (ask.Revision != revision)
                    throw new Refused("changed");
                if (!ask.Choices.Contains(answer))
                    throw new Refused("state");
            }
            if (request is { App: var app })
                Decide(app.Key, new(app.Name, app.Origin, answer == "deny" ? Level.Deny : answer == "read" ? Level.Read : Level.Operate), request);
            else
                Answer(confirm!, answer != "deny");
            if (answer == "deny")
                settled.Add(id);
        }
    }

    /// <summary>決めてあるアプリの許可を変える。null なら、決めていない状態に戻す。</summary>
    public void Set(string key, Level? level)
    {
        lock (gate)
        {
            if (level == Level.Ask)
                throw new Refused("state");
            if (decisions.Apps.TryGetValue(key, out var permit))
                Decide(key, level is { } now ? permit with { Level = now } : null);
            else if (level is not null)
                throw new Refused("gone");
        }
    }

    /// <summary>読む許可のあるアプリ。合成役と裏の取得役（Ears.cs）が、窓の子のアプリの音を取ってよいかを決めるのに使う。</summary>
    public Readable Readable { get { lock (gate) return new(decisions.Newcomer >= Level.Read, decisions.Apps.ToDictionary(each => each.Key, each => each.Value.Level >= Level.Read)); } }

    public Level Of(App app)
    {
        lock (gate)
            return app.Closed ? Level.Deny : decisions.Apps.TryGetValue(app.Key, out var found) ? found.Level : decisions.Newcomer;
    }

    /// <summary>許可か、尋ねていることが変わった。ランタイムには、変わった順に、今の全部を渡す。</summary>
    public void Notify()
    {
        lock (gate)
        {
            var now = Asks.Select(each => each.Id).ToList();
            settled.ExceptWith(now);
            order = [.. order.Intersect(now), .. now.Except(order)];
            save(decisions with { Requests = requests, Answers = answers },
                 [.. requests.Where(each => each.Id != "").Select(each => new Asked(each.Id, each.Owner, null)),
                  .. stakes.Select(each => new Asked(each.Id, each.Owner, null)),
                  .. confirms.Where(each => each.Id != "" && each.Answer is null).Select(each => new Asked(each.Id, each.Owner, null)),
                  .. answers.Select(each => new Asked(each.Id, each.Owner, each.Allowed ? "allowed" : "denied"))]);
        }
        Changed?.Invoke();
    }

    /// <summary>1 つの操作について尋ねていることを、その答えも含めて消す。gate を取ってから呼ぶ。</summary>
    void Drop(Func<Confirm, bool> gone)
    {
        var ids = confirms.Where(gone).Select(each => each.Id).ToHashSet();
        confirms = [.. confirms.Where(each => !gone(each))];
        answers.RemoveAll(each => ids.Contains(each.Id));
    }

    /// <summary>needs までの許可がなく、本人が断ってもいない。</summary>
    bool Lacks(App app, Level needs) => Of(app) is not Level.Deny and var now && now < needs;

    /// <summary>needs までの許可がなければ断る。本人が断っていなければ番号 id で尋ね、wait ミリ秒まで答えを待つ。halted になれば、待つのをやめて断る。</summary>
    public void Need(App app, Level needs, string owner, string who, string id, int wait = 0, CancellationToken halted = default)
    {
        if (app.Closed)
            throw new Refused("closed", new { app = app.Name });
        bool Mine(Request each) => (each.Owner, each.App.Key) == (owner, app.Key);
        if (Lacks(app, needs))
        {
            bool asked;
            lock (gate)
            {
                var old = requests.FirstOrDefault(Mine);
                asked = old is not null && old.Needs >= needs && (old.Id != "" || id == "");
                if (!asked)
                    requests = [.. requests.Where(each => !Mine(each)), new(owner, who, app, old is not null && old.Needs > needs ? old.Needs : needs, old is not null && old.Id != "" ? old.Id : id)];
            }
            if (!asked)
                Notify();
        }
        using var wake = halted.Register(() => { lock (gate) Monitor.PulseAll(gate); });
        var due = Environment.TickCount64 + wait;
        lock (gate)
            while (!halted.IsCancellationRequested && Lacks(app, needs) && requests.Any(Mine) && due - Environment.TickCount64 is > 0 and var left)
                Monitor.Wait(gate, (int)left);
        if (halted.IsCancellationRequested)
            throw new Refused("stopped");
        string? reason, request;
        bool known;
        lock (gate)
        {
            var (now, mine) = (Of(app), requests.FirstOrDefault(Mine));
            reason = now >= needs ? null : now == Level.Deny ? "denied_app" : now == Level.Read && mine is null ? "read_only" : "permission";
            request = reason == "permission" ? mine?.Id : null;
            // 尋ねた会話は、この応答で本人の答えを知る。
            known = reason != "permission" && answers.RemoveAll(each => !each.Once && each.Owner == owner && each.App == app.Key && (reason is not null || each.Needs <= needs)) > 0;
        }
        if (known)
            Notify();
        if (reason is not null)
            throw new Refused(reason, new { app = app.Name, needs, request_id = request });
    }

    /// <summary>窓を配信するために、読む許可を尋ねる。待たずに戻る。答えは番号 id で会話に届く。</summary>
    public void Ask(App app, string owner, string who, string id)
    {
        lock (gate)
        {
            answers.RemoveAll(each => each.Id == id);  // 前に許可した答えを残すと、尋ね直していると伝わらない。
            stakes = [.. stakes.Where(each => each.Id != id), new(id, owner, app.Key)];
            if (!requests.Any(each => (each.Owner, each.App.Key) == (owner, app.Key)))
                requests = [.. requests, new(owner, who, app, Level.Read)];
        }
        Notify();
    }

    /// <summary>Ask の番号で、今も答えを待っているか。頼んだ会話が終わると、答えのないまま待つのをやめる。</summary>
    public bool Awaits(string id)
    {
        lock (gate)
            return stakes.Any(each => each.Id == id);
    }

    /// <summary>Ask の番号では、もう尋ねない。ほかに待つ依頼がなければ、尋ねるのもやめる。もう答えてあれば、会話に届くまで残す。</summary>
    public void Leave(string id)
    {
        lock (gate)
        {
            if (stakes.FirstOrDefault(each => each.Id == id) is not { } stake)
                return;
            stakes = [.. stakes.Where(each => each != stake)];
            requests = [.. requests.Where(each => each.Id != "" || !Waits(stake, each) || stakes.Any(other => Waits(other, each)))];
        }
        Notify();
    }

    static bool Waits(Stake stake, Request request) => (stake.Owner, stake.App) == (request.Owner, request.App.Key);

    /// <summary>尋ねるのをやめた分の番号を消す。gate を取ってから呼ぶ。</summary>
    void Trim() => stakes = [.. stakes.Where(each => requests.Any(request => Waits(each, request)))];

    /// <summary>1 回だけの許可を使い切る。まだなければ、本人に尋ねて断る。結果が分からなくても、同じ許可で 2 回は行わない。</summary>
    public void Spend(Confirm wanted)
    {
        bool? answer;
        var changed = true;
        lock (gate)
        {
            var found = Confirms.FirstOrDefault(wanted.Same);
            answer = found?.Answer;
            if (answer == true)
                Drop(each => each == found);
            else if (answer == false)
                changed = answers.RemoveAll(each => each.Id == found!.Id) > 0;
            else if (found is not null && (found.Id != "" || wanted.Id == ""))
                (wanted, changed) = (found, false);
            else
            {
                Drop(each => (each.Owner, each.Window) == (wanted.Owner, wanted.Window));  // 1 つの窓で尋ねるのは、最後の 1 つだけ。
                answers.RemoveAll(each => each.Once && each.Owner == wanted.Owner && confirms.All(one => one.Id != each.Id));  // 期限が切れて使えない答えも届けない。
                confirms = [.. confirms, wanted];
            }
        }
        if (changed)
            Notify();
        if (answer != true)
            throw new Refused(answer == false ? "declined" : "confirm", new { app = wanted.App.Name, request_id = answer is null ? wanted.Id : null, action = new { operation = wanted.Important.Operation, name = wanted.Important.Name, title = wanted.Important.Title, final = wanted.Important.Final } });
    }

    /// <summary>1 つの操作への本人の答え。尋ね直していれば、前の分への答えは効かない。</summary>
    void Answer(Confirm asked, bool answer)
    {
        lock (gate)
        {
            confirms = [.. Confirms.Select(each => each.Same(asked) ? each with { Answer = answer, Until = Environment.TickCount64 + Valid } : each)];
            if (confirms.FirstOrDefault(asked.Same) is { } found && found.Id != "")
            {
                answers.RemoveAll(each => each.Id == found.Id);
                answers.Add(new(found.Id, found.Owner, found.App.Key, Level.Operate, answer, Once: true));
            }
        }
        Notify();
    }

    /// <summary>1 つの操作について尋ねていることと、その答えを消す。owner があれば、その会話の分だけ。</summary>
    public void Withdraw(string? owner = null)
    {
        lock (gate)
        {
            var before = confirms.Count;
            Drop(each => owner is null || each.Owner == owner);
            if (confirms.Count == before)
                return;
        }
        Notify();
    }

    /// <summary>停止。尋ねていることは残すが、答えは会話に届けない。</summary>
    public void Abandon()
    {
        lock (gate)
        {
            requests = [.. requests.Select(each => each with { Id = "" })];
            stakes = [];
            answers.Clear();
        }
        Notify();
    }

    /// <summary>
    /// 本人の答え。permit が null なら、決めていない状態に戻す。このアプリについて尋ねていたことは、どれも済む。
    /// asked は本人が答えた依頼で、その会話にだけ答えを届ける。設定を変えただけなら null。
    /// </summary>
    void Decide(string key, Permit? permit, Request? asked = null)
    {
        Change(old =>
        {
            var apps = new Dictionary<string, Permit>(old.Apps);
            apps.Remove(key);
            if (permit is not null)
                apps[key] = permit;
            return old with { Apps = apps };
        }, key, asked);
    }

    /// <summary>決めていないアプリの扱い。操作は、アプリごとにだけ許可する。</summary>
    public void Welcome(Level newcomer) => Change(newcomer is Level.Ask or Level.Read ? old => old with { Newcomer = newcomer } : throw new Refused("state"));

    void Change(Func<Decisions, Decisions> change, string? answered = null, Request? asked = null)
    {
        lock (gate)
        {
            decisions = change(decisions);
            Edits++;
            if (asked is not null && requests.FirstOrDefault(each => (each.Owner, each.App.Key) == (asked.Owner, asked.App.Key)) is { } found && found.Id != "")
                answers.Add(new(found.Id, found.Owner, found.App.Key, found.Needs, Of(found.App) >= found.Needs, Once: false));
            if (asked is not null)
                answers.AddRange(stakes.Where(each => Waits(each, asked)).Select(each => new Answered(each.Id, each.Owner, each.App, Level.Read, Of(asked.App) >= Level.Read, Once: false)));
            var left = requests.Where(each => each.App.Key != answered && Lacks(each.App, each.Needs)).ToList();
            settled.UnionWith(requests.Except(left).Select(Name));
            requests = left;
            Trim();
            Drop(each => Of(each.App) != Level.Operate);
            Monitor.PulseAll(gate);
        }
        Notify();
    }

    /// <summary>終わった会話の分と、閉じた窓の分を消す。</summary>
    public void Keep(HashSet<string> owners, HashSet<int> windows)
    {
        lock (gate)
        {
            var before = requests.Count + confirms.Count + answers.Count;
            requests = [.. requests.Where(each => owners.Contains(each.Owner))];
            Trim();
            Drop(each => !owners.Contains(each.Owner) || !windows.Contains(each.Window));
            confirms = [.. confirms.Where(each => each.Until > Environment.TickCount64)];
            answers.RemoveAll(each => !owners.Contains(each.Owner));
            if (requests.Count + confirms.Count + answers.Count == before)
                return;
            Monitor.PulseAll(gate);
        }
        Notify();
    }
}
