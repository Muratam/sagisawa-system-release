using System.Security.Cryptography;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace ComputerUse;

/// <summary>アプリの許可の段階。弱い順で、Operate は Read を含む。Ask は決めていないアプリの扱いだけに使う。電文では小文字で書く。</summary>
[JsonConverter(typeof(LevelNames))]
enum Level { Deny, Ask, Read, Operate }

sealed class LevelNames() : JsonStringEnumConverter<Level>(JsonNamingPolicy.CamelCase);

/// <summary>ユーザーが決めた 1 つのアプリの許可。</summary>
sealed record Permit(string Name, string Origin, Level Level);

/// <summary>
/// 保存する形。中身はここだけが知り、ランタイムは預かるだけ。Newcomer は決めていないアプリの扱いで、Deny にはならない。Lookups は、一覧と未割当の窓の取得の扱い（Lookups.cs）。
/// Requests と Answers は、尋ねていることと届けていない答えで、保存するときだけ入る。
/// </summary>
sealed record Decisions(Level Newcomer, Dictionary<string, Permit> Apps, List<Request>? Requests = null, List<Answered>? Answers = null, Dictionary<string, Consent>? Lookups = null);

/// <summary>ユーザーに尋ねていること。Owner は会話、Who はユーザーに見せるその名前、Needs は必要な段階。Id は、答えを会話に届けるための番号で、届けられなければ空。</summary>
sealed record Request(string Owner, string Who, App App, Level Needs, string Id = "");

/// <summary>番号のある依頼へのユーザーの答え。会話が、要求への応答で結果を知るまで残す。App は Key。</summary>
sealed record Answered(string Id, string Owner, string App, Level Needs, bool Allowed);

/// <summary>配信のために読む許可を待っている、窓のソース 1 つ。Id はその番号。1 つのアプリの窓をいくつも頼めるので、Request とは別に持つ。App は Key。保存はしない。窓の番号が、起動し直すと変わるため。</summary>
sealed record Stake(string Id, string Owner, string App);

/// <summary>ランタイムに知らせる、番号のある依頼。Result は "allowed" か "denied" で、まだ答えがなければ null。</summary>
sealed record Asked(string Request, string Owner, string? Result);

/// <summary>
/// ユーザーの画面に見せる、尋ねていること 1 つ。Id は会話とアプリか、会話と取得の条件で決まる。Revision は見せる中身の全部の印で、変わっていれば、許可は受けない。
/// Requests は、答えを会話に届けるための番号の全部。Choices はできる答え。
/// Content は 1 回だけの許可の中身。Answer は、許可したがまだ使われていなければ "once" で、Until はその期限。一覧の取得では、App は空。
/// </summary>
sealed record Ask(string Id, string Revision, string Owner, string Who, string[] Requests, string App, string? Origin, string Needs, string[] Choices, Content? Content = null, string? Answer = null, long? Until = null);

/// <summary>
/// アプリごとの許可。使える会話のすべてに共通で、次回も残る。Operate なら、保存や削除なども操作ごとには尋ねない。
/// 変えるのはユーザーの画面からの管理（Manage.cs）だけで、会話からの要求では変わらない。
/// </summary>
sealed partial class Permits(Decisions? saved, Action<Decisions, List<Asked>> save)
{
    readonly object gate = new();
    Decisions decisions = new(saved?.Newcomer ?? Level.Ask, saved?.Apps ?? [], Lookups: saved?.Lookups);
    List<Request> requests = saved?.Requests ?? [];
    List<Stake> stakes = [];
    readonly List<Answered> answers = saved?.Answers ?? [];
    readonly HashSet<string> settled = [];  // ユーザーが答えて消えた Ask の Id。後から届いた答えに、回答済みと伝える。尋ね直したら除く。
    List<string> order = [];  // 尋ねた順の、Ask の Id

    /// <summary>許可か、尋ねていることが変わった。どのスレッドからも起きる。受ける側はすぐに戻る。</summary>
    public event Action? Changed;

    public Decisions Decisions { get { lock (gate) return decisions; } }
    public IReadOnlyList<Request> Requests { get { lock (gate) return requests; } }

    /// <summary>許可の設定が変わった回数。</summary>
    public int Edits { get; private set; }

    int revoked;  // 許可を狭めて、読めなくした回数

    /// <summary>ユーザーの画面に見せる、尋ねていることの全部。古い順。</summary>
    public List<Ask> Asks { get { lock (gate) return [.. requests.Select(Show).Concat(onces.Where(Open).Select(Show)).OrderBy(each => order.IndexOf(each.Id) is >= 0 and var at ? at : int.MaxValue)]; } }

    static string Mark(params object?[] parts) => Convert.ToHexStringLower(SHA256.HashData(JsonSerializer.SerializeToUtf8Bytes(parts)))[..16];

    static string Name(Request request) => Mark(request.Owner, request.App.Key);

    static Ask Seal(Ask ask) => ask with { Revision = Mark(ask with { Requests = [] }) };

    Ask Show(Request request) => Seal(new(Name(request), "", request.Owner, request.Who, [.. new[] { request.Id }.Where(each => each != ""), .. stakes.Where(each => Waits(each, request)).Select(each => each.Id)], request.App.Name, request.App.Origin,
        request.Needs.ToString().ToLowerInvariant(), ["deny", "read", "operate"]));  // 操作の依頼でも、読み取りだけを残せるようにする。断ると、読み取りの許可も消える。

    /// <summary>ユーザーの画面からの答え。許可は、見せた中身のままのときだけ受ける。断るのは、中身が変わっていても受ける。</summary>
    public void Answer(string id, string revision, string answer)
    {
        lock (gate)  // 2 つの画面から同時に届いても、先の 1 つだけが効く。
        {
            if (onces.FirstOrDefault(each => Open(each) && Name(each) == id) is { } once)
            {
                Answer(once, revision, answer);
                Notify();
                return;
            }
            var request = requests.FirstOrDefault(each => Name(each) == id) ?? throw new Refused(settled.Contains(id) ? "answered" : "gone");
            var (ask, app) = (Show(request), request.App);
            if (answer != "deny" && ask.Revision != revision)
                throw new Refused("changed");
            if (!ask.Choices.Contains(answer))
                throw new Refused("state");
            Decide(app.Key, new(app.Name, app.Origin, answer == "deny" ? Level.Deny : answer == "read" ? Level.Read : Level.Operate), request);
        }
    }

    /// <summary>決めてあるアプリ（App.Id）の許可を変える。null なら、決めていない状態に戻す。署名のないアプリでは、更新の前と後の許可が同じ id になるので、どちらも変える。</summary>
    public void Set(string id, Level? level)
    {
        lock (gate)
        {
            if (level == Level.Ask)
                throw new Refused("state");
            var found = decisions.Apps.Where(each => App.IdOf(each.Key) == id).ToList();
            foreach (var (key, permit) in found)
                Decide(key, level is { } now ? permit with { Level = now } : null);
            if (found.Count == 0 && level is not null)
                throw new Refused("gone");
        }
    }

    /// <summary>読む許可のあるアプリ。合成役と Child Session の取得役（Ears.cs）が、窓の子のアプリの音を取ってよいかを決めるのに使う。</summary>
    public Readable Readable { get { lock (gate) return new(decisions.Newcomer >= Level.Read, decisions.Apps.ToDictionary(each => each.Key, each => each.Value.Level >= Level.Read), revoked); } }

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
            Await();
            save(decisions with { Requests = requests, Answers = answers },
                 [.. requests.Where(each => each.Id != "").Select(each => new Asked(each.Id, each.Owner, null)),
                  .. stakes.Select(each => new Asked(each.Id, each.Owner, null)),
                  .. onces.Where(each => each.Id != "").Select(each => new Asked(each.Id, each.Owner, each.Allowed switch { null => null, true => "allowed", false => "denied" })),
                  .. answers.Select(each => new Asked(each.Id, each.Owner, each.Allowed ? "allowed" : "denied"))]);
        }
        Changed?.Invoke();
    }

    /// <summary>needs までの許可がなく、ユーザーが断ってもいない。</summary>
    bool Lacks(App app, Level needs) => Of(app) is not Level.Deny and var now && now < needs;

    /// <summary>needs までの許可がなければ断る。ユーザーが断っていなければ番号 id で尋ね、wait ミリ秒まで答えを待つ。halted になれば、待つのをやめて断る。</summary>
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
            reason = now >= needs ? null : now == Level.Deny ? "denied" : now == Level.Read && mine is null ? "read_only" : "permission";
            request = reason == "permission" ? mine?.Id : null;
            // 尋ねた会話は、この応答でユーザーの答えを知る。
            known = reason != "permission" && answers.RemoveAll(each => each.Owner == owner && each.App == app.Key && (reason is not null || each.Needs <= needs)) > 0;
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

    /// <summary>会話が、アプリ（Key）の窓をもう担当していないので、尋ねていたことを消す。配信のために待つ分は残す。</summary>
    public void Withdraw(string owner, string app)
    {
        lock (gate)
        {
            if (requests.FirstOrDefault(each => (each.Owner, each.App.Key) == (owner, app)) is not { } request)
                return;
            requests = [.. requests.Where(each => each != request), .. stakes.Any(each => Waits(each, request)) ? [request with { Id = "", Needs = Level.Read }] : Array.Empty<Request>()];
        }
        Notify();
    }

    static bool Waits(Stake stake, Request request) => (stake.Owner, stake.App) == (request.Owner, request.App.Key);

    /// <summary>尋ねるのをやめた分の番号を消す。gate を取ってから呼ぶ。</summary>
    void Trim() => stakes = [.. stakes.Where(each => requests.Any(request => Waits(each, request)))];

    /// <summary>停止。アプリについて尋ねていることは残すが、答えは会話に届けない。1 回だけの許可と、その確認は消す。</summary>
    public void Abandon()
    {
        lock (gate)
        {
            requests = [.. requests.Select(each => each with { Id = "" })];
            stakes = [];
            onces = [];
            answers.Clear();
        }
        Notify();
    }

    /// <summary>
    /// ユーザーの答え。permit が null なら、決めていない状態に戻す。このアプリについて尋ねていたことは、どれも済む。
    /// asked はユーザーが答えた依頼で、その会話にだけ答えを届ける。設定を変えただけなら null。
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

    /// <summary>決めていないアプリの扱い。対象外のアプリは、どれを選んでも使えない（Of）。</summary>
    public void Welcome(Level newcomer) => Change(newcomer != Level.Deny ? old => old with { Newcomer = newcomer } : throw new Refused("state"));

    void Change(Func<Decisions, Decisions> change, string? answered = null, Request? asked = null)
    {
        lock (gate)
        {
            var old = decisions;
            decisions = change(old);
            static bool Narrows(Level before, Level after) => after < before && after < Level.Read;  // まだ決めていないアプリも、部品なら音を混ぜているので（Ears.cs）、断ったら数える。
            static Level In(Decisions all, string key) => all.Apps.TryGetValue(key, out var found) ? found.Level : all.Newcomer;
            if (Narrows(old.Newcomer, decisions.Newcomer) || old.Apps.Keys.Union(decisions.Apps.Keys).Any(each => Narrows(In(old, each), In(decisions, each))))
                revoked++;
            Edits++;
            if (asked is not null && requests.FirstOrDefault(each => (each.Owner, each.App.Key) == (asked.Owner, asked.App.Key)) is { } found && found.Id != "")
                answers.Add(new(found.Id, found.Owner, found.App.Key, found.Needs, Of(found.App) >= found.Needs));
            if (asked is not null)
                answers.AddRange(stakes.Where(each => Waits(each, asked)).Select(each => new Answered(each.Id, each.Owner, each.App, Level.Read, Of(asked.App) >= Level.Read)));
            var left = requests.Where(each => each.App.Key != answered && Lacks(each.App, each.Needs)).ToList();
            settled.UnionWith(requests.Except(left).Select(Name));
            requests = left;
            Trim();
            Monitor.PulseAll(gate);
        }
        Notify();
    }

    /// <summary>終わった会話の分を消す。</summary>
    public void Keep(HashSet<string> owners)
    {
        lock (gate)
        {
            var before = requests.Count + answers.Count + onces.Count;
            requests = [.. requests.Where(each => owners.Contains(each.Owner))];
            Trim();
            answers.RemoveAll(each => !owners.Contains(each.Owner));
            onces = [.. onces.Where(each => owners.Contains(each.Owner))];
            if (requests.Count + answers.Count + onces.Count == before)
                return;
            Monitor.PulseAll(gate);
        }
        Notify();
    }
}
