namespace ComputerUse;

/// <summary>許可の画面。アプリの許可を決めるのはここだけ。本人がトレイから開く。</summary>
sealed class PermitForm : Form
{
    const int Pause = 700;  // 並びが変わった直後に、読んでいないものを許可しないように、許可のボタンを止める時間（ミリ秒）

    readonly Permits permits;
    readonly string[] peers;  // 許可が及ぶ、別のホスト
    readonly TableLayoutPanel body = new() { Dock = DockStyle.Fill, AutoScroll = true, ColumnCount = 1, Padding = new Padding(12) };
    object[]? shown;
    long changed;

    public PermitForm(Permits permits, string[] peers, Icon icon)
    {
        (this.permits, this.peers) = (permits, peers);
        Text = Texts.PermitTitle;
        Icon = icon;
        AutoScaleMode = AutoScaleMode.Dpi;
        ClientSize = LogicalToDeviceUnits(new Size(600, 480));
        StartPosition = FormStartPosition.CenterScreen;
        MaximizeBox = MinimizeBox = false;
        Controls.Add(body);
        Draw();
    }

    public void Draw()
    {
        var (requests, confirms) = (permits.Requests, permits.Confirms);
        object[] now = [.. requests, .. confirms];
        if (shown is null || !now.SequenceEqual(shown))
            changed = Environment.TickCount64;
        shown = now;
        body.SuspendLayout();
        foreach (var old in body.Controls.Cast<Control>().ToList())
            old.Dispose();
        body.Controls.Clear();
        body.RowStyles.Clear();
        foreach (var request in requests)
            Add(Ask(request));
        foreach (var confirm in confirms.Where(each => each.Answer != false))
            Add(Ask(confirm));
        Add(Row(Label(Texts.Newcomer), Choices([Level.Ask, Level.Read], permits.Decisions.Newcomer, permits.Welcome)));
        Add(Label(permits.Decisions.Apps.Count == 0 ? Texts.NoPermits(peers) : Texts.PermitList(peers), bold: true));
        foreach (var (key, permit) in permits.Decisions.Apps.OrderBy(each => each.Value.Name, StringComparer.CurrentCulture))
            Add(Row(Label($"{permit.Name}\n{permit.Origin}"),
                    Choices([Level.Deny, Level.Read, Level.Operate], permit.Level, level => permits.Decide(key, permit with { Level = level })),
                    Press(Texts.Forget, () => permits.Decide(key, null))));
        body.ResumeLayout();
    }

    void Add(Control control)
    {
        body.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        body.Controls.Add(control);
    }

    GroupBox Ask(Request request)
    {
        var (who, app) = (request.Who, request.App);
        Button Answer(string text, Level level) => Press(text, () => permits.Decide(app.Key, new(app.Name, app.Origin, level), request));
        return Box(Label(Texts.Ask(who, app.Name, request.Needs, peers)), Label(app.Origin),
                   Row(Answer(Texts.Deny, Level.Deny), Later(Answer(Texts.AllowRead, Level.Read), Answer(Texts.AllowOperate, Level.Operate))));
    }

    /// <summary>取り消せない操作の確認。答えた後も、使われるまでは取り消せるように残す。</summary>
    GroupBox Ask(Confirm confirm)
    {
        var important = confirm.Important;
        var detail = new TextBox
        {
            Text = Texts.Detail(important).ReplaceLineEndings(), Multiline = true, ReadOnly = true, ScrollBars = ScrollBars.Vertical, TabStop = false, Size = LogicalToDeviceUnits(new Size(500, 150)),
        };
        List<Control> rows = [Label(Texts.Ask(confirm.Who, confirm.App.Name, important)), detail, Label(confirm.Answer == true ? Texts.Granted : Texts.Once)];
        if (important.Final)
        {
            var warning = Label(Texts.Final, bold: true);
            warning.ForeColor = Color.Firebrick;
            rows.Insert(1, warning);
        }
        var deny = Press(Texts.Deny, () => permits.Answer(confirm, false));
        rows.Add(confirm.Answer == true ? Row(deny) : Row(deny, Later(Press(Texts.AllowOnce, () => permits.Answer(confirm, true)))));
        return Box([.. rows]);
    }

    static GroupBox Box(params Control[] rows)
    {
        var box = new GroupBox { Text = Texts.Asking, AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink, Dock = DockStyle.Top };
        var inside = new FlowLayoutPanel { FlowDirection = FlowDirection.TopDown, AutoSize = true, WrapContents = false, Dock = DockStyle.Fill };
        inside.Controls.AddRange(rows);
        box.Controls.Add(inside);
        return box;
    }

    /// <summary>許可のボタン。並びが変わってから少しの間は押せない。</summary>
    Panel Later(params Button[] buttons)
    {
        var allow = new Panel { AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink, Margin = Padding.Empty, Enabled = false };
        allow.Controls.Add(Row(buttons));
        var timer = new System.Windows.Forms.Timer { Interval = (int)Math.Max(1, changed + Pause - Environment.TickCount64) };
        timer.Tick += (_, _) => { timer.Dispose(); if (!allow.IsDisposed) allow.Enabled = true; };
        timer.Start();
        return allow;
    }

    Label Label(string text, bool bold = false) => new()
    {
        Text = text, AutoSize = true, UseMnemonic = false, MaximumSize = LogicalToDeviceUnits(new Size(bold ? 460 : 300, 0)), Margin = new Padding(3, 6, 3, 6),
        Font = bold ? new Font(Font, FontStyle.Bold) : Font,
    };

    static Button Press(string text, Action run)
    {
        var button = new Button { Text = text, AutoSize = true };
        button.Click += (_, _) => run();
        return button;
    }

    static ComboBox Choices(Level[] levels, Level now, Action<Level> run)
    {
        var box = new ComboBox { DropDownStyle = ComboBoxStyle.DropDownList };
        box.Items.AddRange([.. levels.Select(level => Texts.Levels[level])]);
        box.SelectedIndex = Array.IndexOf(levels, now);
        box.SelectionChangeCommitted += (_, _) => run(levels[box.SelectedIndex]);
        return box;
    }

    static FlowLayoutPanel Row(params Control[] controls)
    {
        var row = new FlowLayoutPanel { AutoSize = true, WrapContents = false };
        row.Controls.AddRange(controls);
        return row;
    }
}
