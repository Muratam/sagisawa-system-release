using System.Text.Json;
using Windows.Win32;

namespace ComputerUse;

/// <summary>タスクトレイのアイコンとメニュー。状態を変えられるのは、ここを本人が操作したときだけ。</summary>
sealed class Tray : ApplicationContext
{
    readonly Channel channel;
    readonly Permits permits;
    readonly Back back;
    readonly Desk desk;
    readonly Streams streams;
    readonly Control ui = new();  // ほかのスレッドの処理を、画面のスレッドに移す。
    readonly NotifyIcon icon = new();
    readonly ToolStripMenuItem state = new() { Enabled = false }, live = new() { Enabled = false };
    readonly ToolStripMenuItem connect, disconnect, stop, release, open, behind, see, end, quiet;
    PermitForm? form;

    public Tray(Channel channel)
    {
        this.channel = channel;
        permits = new Permits(channel.Permits, channel.Keep);
        _ = ui.Handle;
        back = new Back(channel.Address, () => channel.Choice == Choice.Connected, () => ui.Invoke(() => { }));
        desk = new Desk(permits, () => channel.Choice == Choice.Connected, back);
        streams = new Streams(desk, permits, back, () => channel.Choice, channel.Report);
        connect = Item(Texts.Connect, Choice.Connected);
        disconnect = Item(Texts.Disconnect, Choice.Off);
        stop = Item(Texts.Stop, Choice.Stopped);
        release = Item(Texts.Release, Choice.Off);  // 解除しても、接続は本人が別に押す。
        open = new ToolStripMenuItem("", null, (_, _) => Open());
        behind = new ToolStripMenuItem("", null, (_, _) => Behind());
        see = new ToolStripMenuItem(Texts.BackToggle, null, (_, _) => { PInvoke.AllowSetForegroundWindow(uint.MaxValue); back.Tell(View.See); });
        end = new ToolStripMenuItem(Texts.BackQuit, null, (_, _) => { PInvoke.AllowSetForegroundWindow(uint.MaxValue); back.Tell(View.Quit); });
        quiet = new ToolStripMenuItem(Texts.StopStreams, null, (_, _) => streams.Stop());
        icon.ContextMenuStrip = new ContextMenuStrip();
        icon.ContextMenuStrip.Items.AddRange([state, new ToolStripSeparator(), open, new ToolStripSeparator(), behind, see, end, new ToolStripSeparator(), live, quiet, new ToolStripSeparator(), connect, disconnect, stop, release]);
        icon.MouseClick += (_, press) => { if (press.Button == MouseButtons.Left) Open(); };
        permits.Changed += () => ui.BeginInvoke(() => { Show(); form?.Draw(); });
        back.Vanished += () => ui.BeginInvoke(() => Warn(Texts.BackUnopened(Texts.BackVanished)));
        back.Changed += () => ui.BeginInvoke(() =>
        {
            Show();
            if (Texts.BackTroubles.TryGetValue(back.State, out var trouble))
                Warn(trouble);
        });
        streams.Changed += () => ui.BeginInvoke(Show);
        Show();
        icon.Visible = true;
        permits.Notify();  // 前の起動から続く依頼と、続かない依頼を、ランタイムに知らせる。
        channel.Start(Operations(), new() { ["frame"] = order => streams.Frame(order.GetProperty("from").GetString()!, order.GetProperty("stream").GetString()!) }, streams.Accept, alive: (present, known) => { ui.Invoke(() => { }); desk.Keep(present, known); }, ended: () => { back.Dispose(); ui.BeginInvoke(ExitThread); });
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

    ToolStripMenuItem Item(string text, Choice choice) => new(text, null, (_, _) =>
    {
        channel.Choose(choice, choice == Choice.Connected ? () => { } : desk.Halt);
        streams.Refresh();
        if (choice == Choice.Stopped)
            permits.Abandon();
        if (choice == Choice.Connected)
            back.Resume();
        Show();
    });

    void Open()
    {
        if (form is null)
        {
            form = new PermitForm(permits, channel.Peers, TrayIcon.Window);
            form.FormClosed += (_, _) => form = null;
            form.Show();
        }
        form.Activate();
    }

    /// <summary>裏の画面を開く。サインインの画面が前に出るので、会話からは開けない。</summary>
    void Behind()
    {
        if (!PInvoke.WTSIsChildSessionsEnabled(out var enabled) || !enabled)
        {
            using var guide = new Form { Text = Texts.BackTitle, Icon = TrayIcon.Window, AutoScaleMode = AutoScaleMode.Dpi, StartPosition = FormStartPosition.CenterScreen, MaximizeBox = false, MinimizeBox = false };
            guide.ClientSize = guide.LogicalToDeviceUnits(new Size(560, 260));
            guide.Controls.Add(new TextBox { Text = Texts.BackDisabled.ReplaceLineEndings(), Multiline = true, ReadOnly = true, ScrollBars = ScrollBars.Vertical, Dock = DockStyle.Fill, TabStop = false });
            guide.ShowDialog();
            return;
        }
        PInvoke.AllowSetForegroundWindow(uint.MaxValue);  // サインインの画面が、ほかの窓の後ろに出ないようにする。
        Task.Run(() =>
        {
            try
            {
                back.Open();
            }
            catch (Exception error)  // どの理由でも、黙って何も起きないままにしない。
            {
                ui.BeginInvoke(() => Warn(Texts.BackUnopened(error.Message)));
            }
        });
    }

    void Warn(string text) => icon.ShowBalloonTip(10000, Texts.Title, text, ToolTipIcon.Warning);

    void Show()
    {
        var choice = channel.Choice;
        var waiting = permits.Requests.Count + permits.Confirms.Count(each => each.Answer is null);
        state.Text = Texts.States[choice];
        open.Text = Texts.OpenPermits(waiting);
        behind.Text = Texts.Backs[back.State];
        behind.Enabled = back.State == Back.Stage.Closed;
        see.Visible = end.Visible = back.State is not (Back.Stage.Closed or Back.Stage.Signing or Back.Stage.Outdated);
        var (count, seen) = streams.Now;
        live.Text = Texts.Live(count, seen);
        quiet.Enabled = count > 0;
        icon.Text = $"{Texts.Title}（{channel.Name}）: {state.Text}";
        icon.Icon = TrayIcon.Get(choice == Choice.Connected, waiting);
        connect.Enabled = choice == Choice.Off;
        disconnect.Enabled = choice == Choice.Connected;
        stop.Visible = choice != Choice.Stopped;
        release.Visible = choice == Choice.Stopped;
    }

    protected override void Dispose(bool disposing)
    {
        icon.Dispose();  // 残すと、終わった後もトレイにアイコンが見える。
        base.Dispose(disposing);
    }
}
