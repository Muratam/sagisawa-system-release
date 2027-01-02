using System.Text.Json;
using Windows.Win32;
using Windows.Win32.Foundation;

namespace ComputerUse;

/// <summary>タスクトレイのアイコンとメニュー。Web UI が使えなくても、ユーザーがここから止められる。ほかの管理は Manage.cs が受ける。</summary>
sealed class Tray : ApplicationContext
{
    readonly Channel channel;
    readonly Permits permits;
    readonly ChildSession childSession;
    readonly Desk desk;
    readonly Streams streams;
    readonly Control ui = new();  // ほかのスレッドの処理を、画面のスレッドに移す。
    readonly NotifyIcon icon = new();
    readonly ToolStripMenuItem state = new() { Enabled = false }, asks = new() { Enabled = false };
    readonly ToolStripMenuItem connect, stop;
    string? told;  // 最後に知らせた、Child Session の不具合。同じものを、繰り返し知らせない。

    public Tray(Channel channel)
    {
        this.channel = channel;
        permits = new Permits(channel.Permits, channel.Keep);
        _ = ui.Handle;
        childSession = new ChildSession(channel.Address, () => channel.Choice == Choice.Connected, () => ui.Invoke(() => { }));
        desk = new Desk(permits, () => channel.Choice == Choice.Connected, childSession, channel.Starts);
        streams = new Streams(desk, permits, childSession, () => channel.Choice == Choice.Connected, channel.Report, channel.Stopped, channel.Halt);
        connect = new(Texts.Connect, null, (_, _) => Choose(Choice.Connected));
        stop = new(Texts.Stop, null, (_, _) => Choose(Choice.Off));
        icon.ContextMenuStrip = new ContextMenuStrip();
        icon.ContextMenuStrip.Items.AddRange([state, asks, new ToolStripSeparator(), connect, stop]);
        icon.MouseClick += (_, press) =>
        {
            if (press.Button != MouseButtons.Left)
                return;
            icon.ContextMenuStrip.Show(Cursor.Position);
            PInvoke.SetForegroundWindow((HWND)icon.ContextMenuStrip.Handle);  // 前に出さないと、ほかの所を押しても閉じない。
        };
        permits.Changed += () => ui.BeginInvoke(Show);
        childSession.Changed += () => ui.BeginInvoke(() =>
        {
            var trouble = Texts.ChildSessionTroubles.GetValueOrDefault(childSession.State) ?? (childSession.State == ChildSession.Stage.Closed ? childSession.Detail : null);
            if (told != (told = trouble) && trouble is not null)
                icon.ShowBalloonTip(10000, Texts.Title, trouble, ToolTipIcon.Warning);
        });
        Show();
        icon.Visible = true;
        if (channel.Choice == Choice.Off)
            permits.Abandon();  // 動いていない間に止められた。
        else
            permits.Notify();  // 前の起動から続く依頼と、続かない依頼を、ランタイムに知らせる。
        var manage = new Manage(permits, desk, childSession, streams, choice => ui.Invoke(() => Choose(choice)), channel.State);
        var standing = new Dictionary<string, Func<JsonElement, object?>> { ["frame"] = order => streams.Frame(order.GetProperty("from").GetString()!, order.GetProperty("stream").GetString()!) };
        foreach (var name in new[] { "history", "take", "part", "drop" })
            standing[name] = order => streams.Fetch(name, order);
        channel.Start(Operations(), standing, manage.Run, streams.Accept, alive: (present, known) => { ui.Invoke(() => { }); desk.Keep(present, known); }, ended: () => { childSession.Dispose(); ui.BeginInvoke(ExitThread); });
        manage.Start();
    }

    /// <summary>会話からの要求。owner はランタイムが確かめた会話、who はユーザーに見せるその名前、request はユーザーに尋ねるときの番号。許可と状態を変えるものは置かない。</summary>
    Dictionary<string, Func<JsonElement, object?>> Operations()
    {
        static string Owner(JsonElement order) => order.GetProperty("owner").GetString()!;
        static string Who(JsonElement order) => order.GetProperty("who").GetString()!;
        static string Id(JsonElement order) => order.GetProperty("request").GetString()!;
        static JsonElement Given(JsonElement order) => order.GetProperty("given");
        static (string, string)? Receiver(JsonElement to) => to.ValueKind == JsonValueKind.Null ? null : (to.GetProperty("owner").GetString()!, to.GetProperty("who").GetString()!);
        static int Window(JsonElement order) => Given(order).GetProperty("window").GetInt32();
        var operations = new Dictionary<string, Func<JsonElement, object?>>
        {
            ["apps"] = order => desk.List(Owner(order), Who(order), Id(order), Given(order).GetProperty("scope").GetString() == "all"),
            ["attach"] = order => desk.Attach(Owner(order), Who(order), Id(order), new Given(Given(order)).Text("target")!),
            ["handover"] = order => desk.Handover(Owner(order), Given(order).GetProperty("windows").Deserialize<int[]>()!, Receiver(Given(order).GetProperty("to"))),
            ["installed"] = order => desk.Installed(Owner(order), Who(order), Id(order), Given(order)),
            ["open"] = order => desk.Open(Owner(order), Who(order), Id(order), new Given(Given(order)).Text("app_id")!),
            ["batch"] = order => desk.Batch(Owner(order), Who(order), Id(order), Window(order), Given(order).GetProperty("steps")),
        };
        foreach (var name in Elements.Acts.Concat(Elements.Touches).Concat(["screenshot", "snapshot", "text", "find", "wait"]))
            operations[name] = order => desk.Use(Owner(order), Who(order), Id(order), Window(order), name, Given(order));
        operations["close"] = order => desk.Close(Owner(order), Who(order), Id(order), Window(order));  // 作業役への頼み方は部品の操作（Acts）と同じだが、会話への答え方が違う。
        return operations;
    }

    /// <summary>状態を変える。もうその状態なら何もしない。画面のスレッドで呼び、1 つずつ行う。</summary>
    void Choose(Choice choice)
    {
        if (choice == channel.Choice)
            return;
        channel.Choose(choice, choice == Choice.Connected ? () => { } : desk.Halt);
        streams.Refresh();
        if (choice == Choice.Connected)
            childSession.Resume();
        else
            permits.Abandon();
        Show();
    }

    void Show()
    {
        var choice = channel.Choice;
        var waiting = permits.Asks.Count(each => each.Answer is null);
        state.Text = Texts.States[choice];
        asks.Text = Texts.Waiting(waiting);
        asks.Visible = waiting > 0;
        icon.Text = $"{Texts.Title}（{channel.Name}）: {state.Text}";
        icon.Icon = TrayIcon.Get(choice == Choice.Connected, waiting);
        connect.Enabled = choice == Choice.Off;
        stop.Enabled = choice == Choice.Connected;
    }

    protected override void Dispose(bool disposing)
    {
        icon.Dispose();  // 残すと、終わった後もトレイにアイコンが見える。
        base.Dispose(disposing);
    }
}
