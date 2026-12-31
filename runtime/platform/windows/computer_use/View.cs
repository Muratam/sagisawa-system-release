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
/// 裏の画面の表示の窓。Windows に入っているリモートデスクトップの部品で、この PC の子セッションにつなぐ。
/// ランタイムとは別に動き続け、サインインを保つ。普段は隠し、本人がトレイの専用のアイコンから出して見たり、終えたりする。
/// サインインの画面は Windows が出す。パスワードは、このプロセスにも届かない。
/// </summary>
sealed class View : Form
{
    public const string See = "see", Quit = "end";  // 窓口が伝える、本人の指示
    const int Version = 1;  // 窓口との電文の形。変えたら増やす。

    /// <summary>窓口に伝える状態。Session は裏の画面の番号で、サインインの前なら null。</summary>
    public sealed record Said(int Version, uint? Session)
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
    uint? session;  // サインインの後の、裏の画面の番号
    bool leaving;

    /// <summary>server は、窓口（Back.cs）が接続するパイプ。</summary>
    public View(NamedPipeServerStream server)
    {
        this.server = server;
        Text = Texts.BackTitle;
        Icon = icon.Icon = Icons.Draw(Color.SteelBlue, round: false, Texts.BackMark);
        MinimizeBox = false;  // 最小化すると、中の実入力が断られる。
        ClientSize = new Size(Wide / 2, High / 2);
        StartPosition = FormStartPosition.CenterScreen;
        ((ISupportInitialize)rdp).BeginInit();
        rdp.Dock = DockStyle.Fill;
        Controls.Add(rdp);
        ((ISupportInitialize)rdp).EndInit();

        icon.Text = Texts.BackTitle;
        icon.ContextMenuStrip = new ContextMenuStrip();
        var (see, hide) = (new ToolStripMenuItem(Texts.BackSee, null, (_, _) => Reveal(true)), new ToolStripMenuItem(Texts.BackHide, null, (_, _) => Reveal(false)));
        icon.ContextMenuStrip.Items.AddRange([see, hide, new ToolStripSeparator(), new ToolStripMenuItem(Texts.BackEnd, null, (_, _) => End())]);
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
        // クリップボードもドライブも、本人の画面と分ける。Alt+Tab などは、本人の画面の側で効かせる。
        (more.RedirectClipboard, more.RedirectDrives, more.RedirectPrinters, more.RedirectSmartCards) = (false, false, false, false);
        control.SecuredSettings3.KeyboardHookMode = 0;
        rdp.Set("ConnectToChildSession", true);
        rdp.Set("DesktopScaleFactor", 100u);
        rdp.Set("DeviceScaleFactor", 100u);
        control.Connect();
        timer.Start();
        new Thread(Serve) { IsBackground = true }.Start();
    }

    /// <summary>つないできた窓口に状態を伝え続け、本人の指示を受け取る。窓口が切れたことは、書いてみて分かる。</summary>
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
                        server.Write([.. JsonSerializer.SerializeToUtf8Bytes(new Said(Version, session)), (byte)'\n']);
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
                    else if (order == Quit)
                        End();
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
            icon.ShowBalloonTip(5000, Texts.BackTitle, Texts.BackReady, ToolTipIcon.Info);
        }
        else if (state == 0 && Environment.TickCount64 - began > 1000)
            Finish(session is not null && Session.Child is not null ? Texts.BackCut : null);
        else if (session is null && Rejected() >= Tries)
            Finish(Texts.BackRejected);
        else if (session is null && Environment.TickCount64 - began > Signing)
            Finish(Texts.BackLate);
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

    /// <summary>本人が終えることを選んだ。中のアプリも終わる。</summary>
    void End()
    {
        if (session is { } mine)
        {
            if (MessageBox.Show(Texts.BackEnding, Texts.BackTitle, MessageBoxButtons.OKCancel, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) != DialogResult.OK)
                return;
            if (Session.Child == mine)
                PInvoke.WTSLogoffSession(default, mine, false);
        }
        Finish(null);
    }

    void Finish(string? why)
    {
        if (leaving)
            return;
        leaving = true;
        timer.Stop();
        icon.Visible = false;
        server.Dispose();
        if (rdp.Control.Connected != 0)
            rdp.Control.Disconnect();
        if (why is not null)
            MessageBox.Show(why, Texts.BackTitle, MessageBoxButtons.OK, MessageBoxIcon.Information);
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
