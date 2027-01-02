using System.Text.Json;
using System.Text.Json.Serialization;

namespace ComputerUse;

/// <summary>一覧の取得と、未割当の窓の取得の扱い。Ask は毎回確認する。決めていなければ Ask。電文では小文字で書く。</summary>
[JsonConverter(typeof(ConsentNames))]
enum Consent { Ask, Deny, Always }

sealed class ConsentNames() : JsonStringEnumConverter<Consent>(JsonNamingPolicy.CamelCase);

/// <summary>ユーザーに見せる項目 1 つ。</summary>
sealed record Field(string Name, string Value);

/// <summary>1 回だけの許可の中身。項目は、拡張の review.js の contentOf と同じ。</summary>
sealed record Content(string Action, string Title, Field[] Fields, bool Final = false, string Text = "", int Omitted = 0);

/// <summary>
/// 1 回だけの許可と、その確認。Print は条件の全部の印、Target は取得する窓（Desk.cs の Id）で、一覧なら null。
/// Allowed はユーザーの答えで、まだなら null。答えは Until（Unix 時刻のミリ秒）まで効く。Id は答えを会話に届けるための番号で、会話が結果を知ったら空にする。
/// </summary>
sealed record Once(string Name, string Print, string Owner, string Who, string Id, App? App, string? Target, Content Content, bool? Allowed = null, long Until = long.MaxValue);

/// <summary>一覧の取得と、未割当の窓の取得の許可。毎回確認するなら、同じ会話の同じ条件に、10 分以内に 1 回だけ許す。規則は拡張の consent.js の lookUp・consume と同じ。</summary>
sealed partial class Permits
{
    const int Valid = 10 * 60 * 1000;  // 答えが効く時間（ミリ秒）
    const int Kept = 50;  // 残す数。会話が結果を知らないまま期限の切れた答えも、知らせるために残す。

    /// <summary>許可の名前 → 確認で求めるもの（needs）</summary>
    static readonly Dictionary<string, string> Needs = new() { ["app_list"] = "apps", ["installed_apps"] = "installed_apps", ["attach"] = "attach" };

    List<Once> onces = [];  // 保存しない。起動し直すと消える。古い順
    System.Threading.Timer? expiry;  // 許可の期限が切れたら、画面に知らせ直す。

    static long Clock => DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
    static string Name(Once once) => Mark(once.Owner, once.Print);

    /// <summary>画面に見せるもの。答えを待っているか、許可したがまだ使われていない。</summary>
    static bool Open(Once once) => once.Allowed != false && once.Until > Clock;

    /// <summary>今の扱いの全部。granted は Chrome と形をそろえるためで、Windows では要る権限がない。</summary>
    public Dictionary<string, object> Lookups { get { lock (gate) return Needs.Keys.ToDictionary(each => each, each => (object)new { choice = Rule(each), granted = true }); } }

    Consent Rule(string name) => decisions.Lookups?.GetValueOrDefault(name) ?? Consent.Ask;

    /// <summary>扱いを変える。毎回確認するのをやめたら、残っている許可と確認は消える。</summary>
    public void SetLookup(string name, Consent choice)
    {
        if (!Needs.ContainsKey(name))
            throw new Refused("state");
        lock (gate)
        {
            decisions = decisions with { Lookups = new(decisions.Lookups ?? []) { [name] = choice } };
            Edits++;
            if (choice != Consent.Ask)
                onces = [.. onces.Where(each => each.Name != name)];
        }
        Notify();
    }

    /// <summary>
    /// name（app_list・installed_apps・attach）を、1 回行ってよいか。だめなら断る。許可がなければ、番号 id でユーザーに尋ねてから断る。許可は、行う前に消える。
    /// exact は条件の全部（JSON にできる形）で、同じものにだけ許可が効く。conditions は、それをユーザーに見せる形（名前と値）にしたもので、会話への断りにも入る。
    /// shown はユーザーにだけ見せる項目。app と target は、取得する窓のアプリと番号。
    /// </summary>
    public void LookUp(string name, object exact, (string Name, string Value)[] conditions, string owner, string who, string id, (string Name, string Value)[]? shown = null, App? app = null, string? target = null)
    {
        var print = Mark(name, exact);
        bool? allowed;
        lock (gate)
        {
            if (Rule(name) is not Consent.Ask and var choice)
            {
                if (choice == Consent.Always)
                    return;
                throw new Refused("disallowed");
            }
            var old = onces.FirstOrDefault(each => (each.Owner, each.Print) == (owner, print));
            var live = old is not null && old.Until > Clock ? old : null;
            allowed = live?.Allowed;
            if (live is { Allowed: null, Id: not "" })
                id = live.Id;
            var now = allowed switch
            {
                true => null,
                false => live! with { Id = "" },  // 会話は、この応答で答えを知る。
                null => (live ?? new(name, print, owner, who, id, app, target, new(Texts.Lookups[name], "", [.. (shown ?? []).Concat(conditions).Select(each => new Field(each.Name, each.Value))]))) with { Id = id },
            };
            onces = [.. onces.Where(each => each != old), .. now is null ? Array.Empty<Once>() : [now]];
            if (onces.Count > Kept)
                onces.RemoveRange(0, onces.Count - Kept);
        }
        Notify();
        if (allowed == true)
            return;
        var confirmation = new { name = string.Join("・", conditions.Select(each => $"{each.Name}: {each.Value}")), final = false };
        throw allowed == false ? new Refused("declined", new { app = app?.Name, confirmation }) : new Refused("confirm", new { app = app?.Name, needs = Needs[name], confirmation, request_id = id });
    }

    Ask Show(Once once) => Seal(new(Name(once), "", once.Owner, once.Who, once.Id == "" ? [] : [once.Id], once.App?.Name ?? "", once.App?.Origin, Needs[once.Name],
        once.Allowed == true ? ["deny"] : ["deny", "once"], once.Content, once.Allowed == true ? "once" : null, once.Allowed == true ? once.Until : null));

    /// <summary>ユーザーの答え。許可した後でも、使われる前なら取り消せる。gate を取ってから呼ぶ。</summary>
    void Answer(Once once, string revision, string answer)
    {
        var ask = Show(once);
        if (answer != "deny" && (once.Allowed is not null || ask.Revision != revision))
            throw new Refused(once.Allowed is not null ? "answered" : "changed");
        if (!ask.Choices.Contains(answer))
            throw new Refused("state");
        onces = [.. onces.Select(each => each == once ? once with { Allowed = answer == "once", Until = Clock + Valid } : each)];
        if (answer == "deny")
            settled.Add(ask.Id);
    }

    /// <summary>取得する窓が over に当てはまる分を消す。ほかに渡ったか、なくなった。</summary>
    public void Forget(Func<string, bool> over) => Drop(each => each.Target is { } target && over(target));

    /// <summary>取得する窓を尋ねているか。</summary>
    public bool Attaching { get { lock (gate) return onces.Any(each => each.Target is not null); } }

    void Drop(Predicate<Once> over)
    {
        lock (gate)
        {
            if (!onces.Exists(over))
                return;
            onces = [.. onces.Where(each => !over(each))];
        }
        Notify();
    }

    /// <summary>一番早い期限に、知らせ直す。gate を取ってから呼ぶ。</summary>
    void Await()
    {
        expiry?.Dispose();
        var next = onces.Where(each => each.Allowed == true && each.Until > Clock).Select(each => each.Until).DefaultIfEmpty(0).Min();
        expiry = next == 0 ? null : new(_ => Notify(), null, Math.Max(0, next - Clock) + 100, Timeout.Infinite);
    }
}
