using System.Text.Json;
using Windows.Win32;
using Windows.Win32.Foundation;

namespace ComputerUse;

/// <summary>タスクトレイのアイコンとメニュー。Web UI が使えなくても、本人がここから止められる。ほかの管理は Manage.cs が受ける。</summary>
sealed class Tray : ApplicationContext
{
    readonly Channel channel;
    readonly Permits permits;
    readonly Back back;
    readonly Desk desk;
    readonly Streams streams;
    readonly Control ui = new();  // ほかのスレッドの処理を、画面のスレッドに移す。
    readonly NotifyIcon icon = new();
    readonly ToolStripMenuItem state = new() { Enabled = false }, asks = new() { Enabled = false };
    readonly ToolStripMenuItem connect, stop;
    string? told;  // 最後に知らせた、裏の画面の不具合。同じものを、繰り返し知らせない。

    public Tray(Channel channel)
    {
        this.channel = channel;
        permits = new Permits(channel.Permits, channel.Keep);
        _ = ui.Handle;
        back = new Back(channel.Address, () => channel.Choice == Choice.Connected, () => ui.Invoke(() => { }));
        desk = new Desk(permits, () => channel.Choice == Choice.Connected, back);
        streams = new Streams(desk, permits, back, () => channel.Choice == Choice.Connected, channel.Report);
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
        back.Changed += () => ui.BeginInvoke(() =>
        {
            var trouble = Texts.BackTroubles.GetValueOrDefault(back.State) ?? (back.State == Back.Stage.Closed ? back.Detail : null);
            if (told != (told = trouble) && trouble is not null)
                icon.ShowBalloonTip(10000, Texts.Title, trouble, ToolTipIcon.Warning);
        });
        Show();
        icon.Visible = true;
        if (channel.Choice == Choice.Off)
            permits.Abandon();  // 動いていない間に止められた。
        else
            permits.Notify();  // 前の起動から続く依頼と、続かない依頼を、ランタイムに知らせる。
        var manage = new Manage(permits, desk, back, streams, choice => ui.Invoke(() => Choose(choice)), channel.State);
        channel.Start(Operations(), new() { ["frame"] = order => streams.Frame(order.GetProperty("from").GetString()!, order.GetProperty("stream").GetString()!) }, manage.Run, streams.Accept, alive: (present, known) => { ui.Invoke(() => { }); desk.Keep(present, known); }, ended: () => { back.Dispose(); ui.BeginInvoke(ExitThread); });
        manage.Start();
    }

    /// <summary>会話からの要求。owner はランタイムが確かめた会話、who は本人に見せるその名前、request は本人に尋ねるときの番号。許可と状態を変えるものは置かない。</summary>
    Dictionary<string, Func<JsonElement, object?>> Operations()
    {
        static string Owner(JsonElement order) => order.GetProperty("owner").GetString()!;
        static string Who(JsonElement order) => order.GetProperty("who").GetString()!;
        static string Id(JsonElement order) => order.GetProperty("request").GetString()!;
        static JsonElement Given(JsonElement order) => order.GetProperty("given");
        static int Window(JsonElement order) => Given(order).GetProperty("window").GetInt32();
        var operations = new Dictionary<string, Func<JsonElement, object?>>
        {
            ["windows"] = order => desk.List(Owner(order)),
            ["attach"] = order => desk.Attach(Owner(order), Who(order), Id(order), Window(order), new Given(Given(order)).Flag("operate") ? Level.Operate : Level.Read, new Given(Given(order)).Number("timeout_ms", 0)),
            ["release"] = order => desk.Release(Owner(order), Window(order)),
            ["start"] = order => desk.Start(Owner(order), Who(order), Id(order), new Given(Given(order)).Text("path")!, new Given(Given(order)).Number("timeout_ms", 0)),
            ["batch"] = order => desk.Batch(Owner(order), Who(order), Id(order), Window(order), Given(order).GetProperty("steps")),
        };
        foreach (var name in Elements.Acts.Concat(Elements.Touches).Concat(["screenshot", "snapshot", "read"]))
            operations[name] = order => desk.Use(Owner(order), Who(order), Id(order), Window(order), name, Given(order));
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
            back.Resume();
        else
            permits.Abandon();
        Show();
    }

    void Show()
    {
        var choice = channel.Choice;
        var waiting = permits.Requests.Count + permits.Confirms.Count(each => each.Answer is null);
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
