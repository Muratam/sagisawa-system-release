using System.Text.Json;

namespace ComputerUse;

/// <summary>
/// ユーザーの画面（Web UI）からの管理。変わるたびに今の姿の全部をランタイムに知らせ、変更の頼みを受ける。停止中も動く。
/// 会話からの操作（Tray.cs の Operations）とは表を分け、どちらからも、もう片方は呼べない。決めるのは Permits・Desk・ChildSession・Streams で、ここでは持たない。
/// choose は、トレイと同じ処理で状態を変える。
/// </summary>
sealed class Manage(Permits permits, Desk desk, ChildSession childSession, Streams streams, Action<Choice> choose, Action<object> send)
{
    readonly AutoResetEvent changed = new(false);
    readonly Lock telling = new();  // 古い姿を、新しい姿の後に送らない。

    public void Start()
    {
        foreach (var watch in new Action<Action>[] { on => permits.Changed += on, on => desk.Changed += on, on => childSession.Changed += on, on => streams.Changed += on })
            watch(() => changed.Set());
        new Thread(() =>
        {
            for (; ; changed.WaitOne())
                Tell();
        }) { IsBackground = true }.Start();
    }

    /// <summary>今の姿を送る。</summary>
    void Tell()
    {
        using var one = telling.EnterScope();
        var (count, seen) = streams.Now;
        send(new
        {
            asks = permits.Asks,
            child_session = new { state = childSession.State, visible = childSession.Visible, detail = childSession.Detail },
            streams = new { count, seen_at = seen },
            lookups = permits.Lookups,
            marks = new { permissions = permits.Edits, windows = desk.Moves },
        });
    }

    /// <summary>頼みを行い、応答の中身を返す。変えたときは、応答より先に今の姿を送る。</summary>
    public object Run(string name, JsonElement given)
    {
        string Text(string key) => given.GetProperty(key).GetString()!;
        switch (name)
        {
            case "permissions":
                return Permissions();
            case "apps":
                return desk.Survey();
            case "icons":
                return desk.Pictures();
        }
        try
        {
            switch (name)
            {
                case "choose":
                    choose(Enum.Parse<Choice>(Text("choice"), ignoreCase: true));
                    break;
                case "answer":
                    permits.Answer(Text("id"), Text("revision"), Text("answer"));
                    break;
                case "set_app":
                    permits.Set(Text("app"), given.GetProperty("level").Deserialize<Level?>());
                    return Permissions();
                case "set_newcomer":
                    permits.Welcome(given.GetProperty("level").Deserialize<Level>());
                    return Permissions();
                case "set_lookup":
                    permits.SetLookup(Text("name"), given.GetProperty("choice").Deserialize<Consent>());
                    return Permissions();
                case "assign":
                    var to = given.GetProperty("to");
                    desk.Assign(given.GetProperty("windows").Deserialize<string[]>()!, to.ValueKind == JsonValueKind.Null ? null : (to.GetProperty("owner").GetString()!, to.GetProperty("who").GetString()!));
                    return desk.Survey();
                case "child_session":
                    childSession.Order(Text("order"), given.TryGetProperty("from", out var from) ? from.Deserialize<ChildSession.Stage[]>()! : []);
                    break;
                case "unstream":
                    streams.Stop();
                    break;
                default:
                    throw new Refused("unknown");
            }
            return new { };
        }
        catch (Exception error) when (error is not Refused)
        {
            throw new Refused("failed", new { detail = Texts.Unmanaged(error.Message) }, Outcome.Unknown);  // 画面にそのまま出せる文にする。
        }
        finally
        {
            Tell();
        }
    }

    /// <summary>署名のないアプリは、更新の前と後の許可が同じ app_id になる。1 つにまとめ、残っている許可を見落とさせないように、強い方を見せる。変えると、Permits.Set が両方に効かせる。</summary>
    object Permissions()
    {
        var now = permits.Decisions;
        var apps = now.Apps.GroupBy(each => App.IdOf(each.Key), each => each.Value).Select(each => (Id: each.Key, Permit: each.MaxBy(one => one.Level)!));
        return new { newcomer = now.Newcomer, lookups = permits.Lookups, apps = apps.OrderBy(each => each.Permit.Name, StringComparer.CurrentCulture).Select(each => new { app_id = each.Id, name = each.Permit.Name, origin = each.Permit.Origin, level = each.Permit.Level }) };
    }
}
