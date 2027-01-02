using System.ComponentModel;
using System.Diagnostics.Eventing.Reader;
using System.IO.Pipes;
using System.Runtime.InteropServices;
using System.Text.Json;
using Windows.Win32;
using Windows.Win32.Foundation;
using Windows.Win32.UI.WindowsAndMessaging;

namespace ComputerUse;

/// <summary>
/// Child Session の表示の窓。Windows に入っているリモートデスクトップの部品で、この PC の子セッションにつなぐ。
/// ランタイムとは別に動き続け、サインインを保つ。普段は隠し、ユーザーが管理の画面（Manage.cs）か、ランタイムが止まっていても使える専用のアイコンから、出して見たり、終えたりする。
/// サインインの画面は Windows が出す。パスワードは、このプロセスにも届かない。
/// </summary>
sealed class View : Form
{
    public const string See = "see", End = "end", Quit = "quit", Cancel = "cancel";  // 窓口が伝える、ユーザーの指示。出すか隠す、確かめてから終える、確かめずに終える、サインインの前ならやめる
    const int Version = 1;  // 窓口との電文の形。増やすと、開いている Child Session が使えなくなる。省ける項目を足すだけなら、増やさない。

    /// <summary>窓口に伝える状態。Session は Child Session の番号で、サインインの前なら null。Quits は Quit と Cancel を受けられるかで、前の版の窓なら偽。Ended は、ユーザーが終えたのではなく閉じるときの理由。</summary>
    public sealed record Said(int Version, uint? Session, bool Quits = false, string? Ended = null)
    {
        /// <summary>版が違うか、読めなければ null。</summary>
        public static Said? Read(string line)
        {
            try
            {
                return JsonSerializer.Deserialize<Said>(line) is { } said && said.Version == View.Version ? said : null;
            }
            catch (JsonException)
            {
                return null;
            }
        }
    }

    const int Wide = 1920, High = 1080;
    const int Signing = 5 * 60 * 1000;  // サインインを待つ時間（ミリ秒）
    const int Tries = 2;  // サインインがこれだけ断られたら止める。続けると、アカウントが一時的に使えなくなる。

    readonly NamedPipeServerStream server;
    readonly Rdp rdp = new();
    readonly NotifyIcon icon = new();
    readonly System.Windows.Forms.Timer timer = new() { Interval = 200 };
    readonly long began = Environment.TickCount64;
    readonly DateTime since = DateTime.UtcNow;
    uint? session;  // サインインの後の、Child Session の番号
    Thread? serving;
    string? ended;  // ユーザーが終えたのではなく閉じるときの理由
    volatile bool leaving;

    /// <summary>server は、窓口（ChildSession.cs）が接続するパイプ。</summary>
    public View(NamedPipeServerStream server)
    {
        this.server = server;
        Text = Texts.ChildSessionTitle;
        using (var picture = Icons.Screens(SystemInformation.SmallIconSize.Width))
            Icon = icon.Icon = Icon.FromHandle(picture.GetHicon());
        MinimizeBox = false;  // 最小化すると、中の実入力が断られる。
        ClientSize = new Size(Wide / 2, High / 2);
        StartPosition = FormStartPosition.CenterScreen;
        ((ISupportInitialize)rdp).BeginInit();
        rdp.Dock = DockStyle.Fill;
        Controls.Add(rdp);
        ((ISupportInitialize)rdp).EndInit();

        icon.Text = Texts.ChildSessionTitle;
        icon.ContextMenuStrip = new ContextMenuStrip();
        var (see, hide) = (new ToolStripMenuItem(Texts.ChildSessionSee, null, (_, _) => Reveal(true)), new ToolStripMenuItem(Texts.ChildSessionHide, null, (_, _) => Reveal(false)));
        icon.ContextMenuStrip.Items.AddRange([see, hide, new ToolStripSeparator(), new ToolStripMenuItem(Texts.ChildSessionEnd, null, (_, _) => Close(ask: true))]);
        icon.ContextMenuStrip.Opening += (_, _) => (see.Visible, hide.Visible) = (!Seen, Seen);
        icon.MouseClick += (_, press) => { if (press.Button == MouseButtons.Left) Reveal(!Seen); };
        icon.Visible = true;
        timer.Tick += (_, _) => Look();
    }

    bool Seen => PInvoke.IsWindowVisible((HWND)Handle);

    /// <summary>出すか隠す。Form.Hide では部品が表示を止めるので、窓だけを隠す。</summary>
    void Reveal(bool shown)
    {
        PInvoke.ShowWindow((HWND)Handle, shown ? SHOW_WINDOW_CMD.SW_SHOWNORMAL : SHOW_WINDOW_CMD.SW_HIDE);
        if (shown)
            Activate();
    }

    protected override void OnShown(EventArgs e)
    {
        base.OnShown(e);
        Activate();
        var control = rdp.Control;
        control.Server = "localhost";
        (control.DesktopWidth, control.DesktopHeight, control.ColorDepth) = (Wide, High, 32);
        var more = control.AdvancedSettings9;
        (more.EnableCredSspSupport, more.AuthenticationLevel, more.SmartSizing, more.GrabFocusOnConnect, more.ContainerHandledFullScreen) = (true, 0, true, false, 1);
        // クリップボードもドライブも、ユーザーの画面と分ける。Alt+Tab などは、ユーザーの画面の側で効かせる。
        (more.RedirectClipboard, more.RedirectDrives, more.RedirectPrinters, more.RedirectSmartCards) = (false, false, false, false);
        control.SecuredSettings3.KeyboardHookMode = 0;
        rdp.Set("ConnectToChildSession", true);
        rdp.Set("DesktopScaleFactor", 100u);
        rdp.Set("DeviceScaleFactor", 100u);
        control.Connect();
        timer.Start();
        serving = new Thread(Serve) { IsBackground = true };
        serving.Start();
    }

    /// <summary>つないできた窓口に状態を伝え続け、ユーザーの指示を受け取る。窓口が切れたことは、書いてみて分かる。</summary>
    void Serve()
    {
        try
        {
            for (; ; server.Disconnect())
                try
                {
                    server.WaitForConnection();
                    if (!Pipes.Known(server, Session.Own))
                        continue;
                    new Thread(Hear) { IsBackground = true }.Start();
                    for (; ; Thread.Sleep(200))
                    {
                        var last = leaving;
                        server.Write([.. JsonSerializer.SerializeToUtf8Bytes(new Said(Version, session, true, ended)), (byte)'\n']);
                        if (!last)
                            continue;
                        server.WaitForPipeDrain();
                        return;
                    }
                }
                catch (IOException) { }
        }
        catch (Exception error) when (Pipes.Cut(error)) { }  // 終えるところ。
    }

    void Hear()
    {
        try
        {
            using var reader = new StreamReader(server, leaveOpen: true);
            while (reader.ReadLine() is { } order)
                BeginInvoke(() =>
                {
                    if (order == See)
                        Reveal(!Seen);
                    else if (order is End or Quit)
                        Close(ask: order == End);
                    else if (order == Cancel && session is null)  // サインインが済んだことは、窓口に遅れて伝わる。終えてよいかは、ここで決める。
                        Close(ask: false);
                });
        }
        catch (Exception error) when (Pipes.Cut(error) || error is InvalidOperationException) { }  // 切れた。
    }

    void Look()
    {
        if (WindowState == FormWindowState.Minimized)  // 「デスクトップの表示」など
        {
            WindowState = FormWindowState.Normal;
            Reveal(false);
        }
        int state = rdp.Control.Connected;
        if (state == 1 && session is null && Session.Child is { } found)
        {
            session = found;
            Reveal(false);
            icon.ShowBalloonTip(5000, Texts.ChildSessionTitle, Texts.ChildSessionReady, ToolTipIcon.Info);
        }
        else if (state == 0 && Environment.TickCount64 - began > 1000)
            Finish(session is not null && Session.Child is not null ? Texts.ChildSessionCut : null);
        else if (session is null && Rejected() >= Tries)
            Finish(Texts.ChildSessionRejected);
        else if (session is null && Environment.TickCount64 - began > Signing)
            Finish(Texts.ChildSessionLate);
    }

    /// <summary>開き始めてから、サインインが断られた数。部品は知らせずに尋ね直すので、Windows の記録で数える。利用者の名前などは読まない。</summary>
    int Rejected()
    {
        var query = $"*[System[EventID=4022 and TimeCreated[@SystemTime>='{since:o}']] and EventData[Data[@Name='Status']!='0x0']]";
        try
        {
            using var reader = new EventLogReader(new EventLogQuery("Microsoft-Windows-NTLM/Operational", PathType.LogName, query));
            var count = 0;
            while (reader.ReadEvent() is { } found)
            {
                found.Dispose();
                count++;
            }
            return count;
        }
        catch (EventLogException)
        {
            return 0;  // この記録のない Windows では、数えられない。
        }
    }

    /// <summary>ユーザーが終えることを選んだ。中のアプリも終わる。サインインの前なら、つなぐのをやめるだけで、前から中にあるアプリは残る。管理の画面で確かめてあれば、尋ねない。離れた所からは答えられない。</summary>
    void Close(bool ask)
    {
        if (session is { } mine)
        {
            if (ask && MessageBox.Show(Texts.ChildSessionEnding, Texts.ChildSessionTitle, MessageBoxButtons.OKCancel, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) != DialogResult.OK)
                return;
            if (Session.Child == mine)
                PInvoke.WTSLogoffSession(default, mine, false);
        }
        Finish(null);
    }

    /// <summary>why は、ユーザーが終えたのではなく閉じる理由で、窓口を通して管理の画面に出る。</summary>
    void Finish(string? why)
    {
        if (leaving)
            return;
        ended = why;
        leaving = true;
        timer.Stop();
        icon.Visible = false;
        serving?.Join(500);  // 窓口がつながっていれば、理由が届くのを待つ。
        server.Dispose();
        if (rdp.Control.Connected != 0)
            rdp.Control.Disconnect();
        Close();
    }

    protected override void OnFormClosing(FormClosingEventArgs e)
    {
        if (!leaving && e.CloseReason == CloseReason.UserClosing)
        {
            if (session is null)
                Finish(null);  // サインインをやめる。
            else
            {
                e.Cancel = true;
                Reveal(false);
            }
        }
        base.OnFormClosing(e);
    }

    /// <summary>リモートデスクトップの部品（MsRdpClient の ActiveX コントロール）</summary>
    sealed class Rdp() : AxHost("8b918b82-7985-4c24-89df-c33ad2bbfbcd")
    {
        [ComImport, Guid("302D8188-0052-4807-806A-362B628F9AC5"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        interface IExtended  // IMsRdpExtendedSettings
        {
            void put_Property([MarshalAs(UnmanagedType.BStr)] string name, [In] ref object value);
        }

        public dynamic Control => GetOcx()!;
        public void Set(string name, object value) => ((IExtended)GetOcx()!).put_Property(name, ref value);
    }
}
