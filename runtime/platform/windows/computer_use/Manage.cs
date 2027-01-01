using System.Text.Json;

namespace ComputerUse;

/// <summary>
/// 本人の画面（Web UI）からの管理。変わるたびに今の姿の全部をランタイムに知らせ、変更の頼みを受ける。停止中も動く。
/// 会話からの操作（Tray.cs の Operations）とは表を分け、どちらからも、もう片方は呼べない。決めるのは Permits・Desk・Back・Streams で、ここでは持たない。
/// choose は、トレイと同じ処理で状態を変える。
/// </summary>
sealed class Manage(Permits permits, Desk desk, Back back, Streams streams, Action<Choice> choose, Action<object> send)
{
    readonly AutoResetEvent changed = new(false);
    readonly Lock telling = new();  // 古い姿を、新しい姿の後に送らない。

    public void Start()
    {
        foreach (var watch in new Action<Action>[] { on => permits.Changed += on, on => desk.Changed += on, on => back.Changed += on, on => streams.Changed += on })
            watch(() => changed.Set());
        new Thread(() =>
        {
            for (; ; changed.WaitOne())
                Tell();
        }) { IsBackground = true }.Start();
    }

    /// <summary>今の姿を送る。確認の中身には本人の入力が入るので、ランタイムも保存しない。</summary>
    void Tell()
    {
        using var one = telling.EnterScope();
        var (count, seen) = streams.Now;
        send(new
        {
            asks = permits.Asks,
            back = new { state = back.State, visible = back.Visible, detail = back.Detail },
            streams = new { count, seen_at = seen },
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
            case "windows":
                return desk.Windows();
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
                case "assign":
                    var to = given.GetProperty("to");
                    desk.Assign(given.GetProperty("windows").Deserialize<string[]>()!, to.ValueKind == JsonValueKind.Null ? null : (to.GetProperty("owner").GetString()!, to.GetProperty("who").GetString()!));
                    return desk.Windows();
                case "back":
                    back.Order(Text("order"), given.TryGetProperty("from", out var from) ? from.Deserialize<Back.Stage[]>()! : []);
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

    object Permissions()
    {
        var now = permits.Decisions;
        return new { newcomer = now.Newcomer, apps = now.Apps.OrderBy(each => each.Value.Name, StringComparer.CurrentCulture).Select(each => new { id = each.Key, name = each.Value.Name, origin = each.Value.Origin, level = each.Value.Level }) };
    }
}
