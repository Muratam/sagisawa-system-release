using System.Runtime.InteropServices;
using Windows.Win32;
using Windows.Win32.UI.Input.KeyboardAndMouse;
using Windows.Win32.UI.WindowsAndMessaging;
using static Windows.Win32.UI.Input.KeyboardAndMouse.MOUSE_EVENT_FLAGS;

namespace ComputerUse;

/// <summary>
/// マウスとキーの実入力。Child Session（Windows の子セッション）の中でだけ動く。
/// Child Session の番号は、窓口が Windows に尋ねて、操作役（Hand.cs）と作業プロセスの起動時に渡す。渡されていないプロセスでは、何も送れない。
/// </summary>
static class Input
{
    public const nuint Mark = 0x5A61, Trial = Mark + 1;  // こちらが送った入力の印（Shield.cs）。Trial は、入力が通るかを試すだけのもので、数えない。

    static uint? childSession;

    /// <summary>これまでに送った数。途中で断られたときに、何か届いたかを見分ける。</summary>
    public static int Sent { get; private set; }

    /// <summary>session を Child Session として、実入力を使えるようにする。このプロセスがそこにいなければ断る。</summary>
    public static void Allow(uint session)
    {
        childSession = session;
        Check();
    }

    /// <summary>ユーザーの画面なら断る。1 回送るたびと、ほかの入力を捨て始める前（Shield.cs）に確かめる。</summary>
    public static void Check()
    {
        if (childSession is not { } session || Session.Own != session || session == PInvoke.WTSGetActiveConsoleSessionId() || PInvoke.GetSystemMetrics(SYSTEM_METRICS_INDEX.SM_REMOTESESSION) == 0)
            throw new Refused("own_screen");
    }

    static void Send(params ReadOnlySpan<INPUT> inputs)
    {
        Check();
        var sent = (int)PInvoke.SendInput(inputs, Marshal.SizeOf<INPUT>());
        Sent += inputs[0].Anonymous.mi.dwExtraInfo == Trial && inputs[0].type == INPUT_TYPE.INPUT_MOUSE ? 0 : sent;
        if (sent < inputs.Length)
            throw new Refused("blocked");  // 管理者の確認画面が出ているか、表示が切れている。
    }

    /// <summary>入力が断られる状態なら、wait ミリ秒まで終わるのを待つ。それでも断られるなら断る。</summary>
    public static void Ready(int wait)
    {
        Check();
        for (var due = Environment.TickCount64 + wait; ; Thread.Sleep(200))
            if (Open())
                return;
            else if (Environment.TickCount64 >= due)
                throw new Refused("blocked");
    }

    /// <summary>入力が通る状態か。動かない入力で試す。権限の高い窓が前面にあると、入力は断られずに捨てられるので、別に確かめる。</summary>
    static unsafe bool Open()
    {
        uint process;
        if (PInvoke.GetForegroundWindow() is { IsNull: false } front && PInvoke.GetWindowThreadProcessId(front, &process) != 0 && Apps.Stronger(process))
            return false;
        try
        {
            var trial = Mouse(MOUSEEVENTF_MOVE, 0, 0);
            trial.Anonymous.mi.dwExtraInfo = Trial;
            Send(trial);
            return true;
        }
        catch (Refused)  // 断られたか、表示が切れて Child Session と確かめられない。
        {
            return false;
        }
    }

    static INPUT Mouse(MOUSE_EVENT_FLAGS flags, int x, int y, int data = 0)
    {
        var input = new INPUT { type = INPUT_TYPE.INPUT_MOUSE };
        input.Anonymous.mi = new() { dwFlags = flags, dx = x, dy = y, mouseData = (uint)data, dwExtraInfo = Mark };
        return input;
    }

    static INPUT Key(VIRTUAL_KEY key, bool up)
    {
        var input = new INPUT { type = INPUT_TYPE.INPUT_KEYBOARD };
        // テンキーではない方の矢印や Delete などには、印が要る。
        var extended = key is >= VIRTUAL_KEY.VK_PRIOR and <= VIRTUAL_KEY.VK_DOWN or VIRTUAL_KEY.VK_INSERT or VIRTUAL_KEY.VK_DELETE;
        input.Anonymous.ki = new()
        {
            wVk = key, wScan = (ushort)PInvoke.MapVirtualKey((uint)key, MAP_VIRTUAL_KEY_TYPE.MAPVK_VK_TO_VSC),
            dwFlags = (up ? KEYBD_EVENT_FLAGS.KEYEVENTF_KEYUP : 0) | (extended ? KEYBD_EVENT_FLAGS.KEYEVENTF_EXTENDEDKEY : 0), dwExtraInfo = Mark,
        };
        return input;
    }

    /// <summary>画面の上の位置へ動かす。</summary>
    public static void Move(Point to) => Send(To(to));

    /// <summary>マウスが、その位置にあるか。画面の外には置けず、ユーザーが Child Session を操作していれば、ずれる。</summary>
    public static bool Placed(Point at) => PInvoke.GetCursorPos(out var now) && Math.Abs(now.X - at.X) <= 1 && Math.Abs(now.Y - at.Y) <= 1;

    static INPUT To(Point to)
    {
        static int Metric(SYSTEM_METRICS_INDEX index) => PInvoke.GetSystemMetrics(index);
        // 全部のモニターを合わせた範囲を、0〜65535 で表す。
        static int Scale(int at, int from, int size) => (int)(((at - from) * 65536L + size / 2 + 32768) / size);
        var x = Scale(to.X, Metric(SYSTEM_METRICS_INDEX.SM_XVIRTUALSCREEN), Metric(SYSTEM_METRICS_INDEX.SM_CXVIRTUALSCREEN));
        var y = Scale(to.Y, Metric(SYSTEM_METRICS_INDEX.SM_YVIRTUALSCREEN), Metric(SYSTEM_METRICS_INDEX.SM_CYVIRTUALSCREEN));
        return Mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, x, y);
    }

    /// <summary>at で、左か右のボタンを押すか離す。位置がずれないように、動かすのと一度に送る。主と副のボタンを入れ替える設定なら、逆のボタンを使う。</summary>
    public static void Button(Point at, bool right, bool up)
    {
        var other = right != Swapped;
        Send(To(at), Mouse(other ? up ? MOUSEEVENTF_RIGHTUP : MOUSEEVENTF_RIGHTDOWN : up ? MOUSEEVENTF_LEFTUP : MOUSEEVENTF_LEFTDOWN, 0, 0));
    }

    /// <summary>at でホイールを amount 段だけ回す。正なら上か右。</summary>
    public static void Wheel(Point at, int amount, bool sideways)
    {
        for (var left = Math.Abs(amount); left > 0; left--, Thread.Sleep(15))
            Send(To(at), Mouse(sideways ? MOUSEEVENTF_HWHEEL : MOUSEEVENTF_WHEEL, 0, 0, Math.Sign(amount) * 120));
    }

    public static void Down(params ReadOnlySpan<VIRTUAL_KEY> keys)
    {
        foreach (var key in keys)
            Send(Key(key, up: false));
    }

    /// <summary>文字を、日本語入力を通さずにそのまま入れる。</summary>
    public static void Type(string text)
    {
        foreach (var unit in text)
        {
            INPUT Unit(KEYBD_EVENT_FLAGS flags)
            {
                var input = new INPUT { type = INPUT_TYPE.INPUT_KEYBOARD };
                input.Anonymous.ki = new() { wScan = unit, dwFlags = KEYBD_EVENT_FLAGS.KEYEVENTF_UNICODE | flags, dwExtraInfo = Mark };
                return input;
            }
            Send(Unit(0), Unit(KEYBD_EVENT_FLAGS.KEYEVENTF_KEYUP));
        }
    }

    /// <summary>主と副のボタンを入れ替える設定か。</summary>
    static bool Swapped => PInvoke.GetSystemMetrics(SYSTEM_METRICS_INDEX.SM_SWAPBUTTON) != 0;

    /// <summary>操作が押す物。</summary>
    public static VIRTUAL_KEY[] Pressed(string operation, Given given) =>
    [
        .. operation switch
        {
            "click" or "drag" => [(operation == "click" && given.Text("button") == "right") != Swapped ? VIRTUAL_KEY.VK_RBUTTON : VIRTUAL_KEY.VK_LBUTTON],
            "key" => Keys.Read(given.Text("key")!).All,
            _ => Array.Empty<VIRTUAL_KEY>(),
        },
        .. Keys.Hold(given.List("hold")),
    ];

    /// <summary>
    /// 押したままのボタンとキーを、すべて離す。残っているか、分からなければ false。
    /// surely は、今の状態によらず離す物。確認画面が出て閉じると、Windows では押していないことになるが、アプリには離したことが届いていない。
    /// </summary>
    public static bool Release(params ReadOnlySpan<VIRTUAL_KEY> surely)
    {
        if (!Open())  // 管理者の確認画面が出ている間は、押していても、押していないと答えることがある。
            return false;
        var free = true;
        for (var each = 1; each < 255; each++)
        {
            if (PInvoke.GetAsyncKeyState(each) >= 0 && !surely.Contains((VIRTUAL_KEY)each))
                continue;
            try
            {
                Send((VIRTUAL_KEY)each switch
                {
                    VIRTUAL_KEY.VK_LBUTTON => Mouse(MOUSEEVENTF_LEFTUP, 0, 0),
                    VIRTUAL_KEY.VK_RBUTTON => Mouse(MOUSEEVENTF_RIGHTUP, 0, 0),
                    VIRTUAL_KEY.VK_MBUTTON => Mouse(MOUSEEVENTF_MIDDLEUP, 0, 0),
                    VIRTUAL_KEY.VK_XBUTTON1 => Mouse(MOUSEEVENTF_XUP, 0, 0, 1),
                    VIRTUAL_KEY.VK_XBUTTON2 => Mouse(MOUSEEVENTF_XUP, 0, 0, 2),
                    var key => Key(key, up: true),
                });
            }
            catch (Refused)
            {
                free = false;
            }
        }
        return free && Open();  // 調べる間に確認画面が出たかもしれない。
    }
}

/// <summary>「Control+S」のように書いたキー。書き方は Chrome の操作（debug.js の keyOf）と同じで、F1〜F12 と Insert も使える。</summary>
sealed record Keys(bool Shift, bool Control, bool Alt, VIRTUAL_KEY Key, string Last)
{
    static readonly Dictionary<string, VIRTUAL_KEY> Named = new(StringComparer.OrdinalIgnoreCase)
    {
        ["Enter"] = VIRTUAL_KEY.VK_RETURN, ["Tab"] = VIRTUAL_KEY.VK_TAB, ["Escape"] = VIRTUAL_KEY.VK_ESCAPE, ["Space"] = VIRTUAL_KEY.VK_SPACE, ["Backspace"] = VIRTUAL_KEY.VK_BACK,
        ["Delete"] = VIRTUAL_KEY.VK_DELETE, ["Insert"] = VIRTUAL_KEY.VK_INSERT, ["Home"] = VIRTUAL_KEY.VK_HOME, ["End"] = VIRTUAL_KEY.VK_END, ["PageUp"] = VIRTUAL_KEY.VK_PRIOR, ["PageDown"] = VIRTUAL_KEY.VK_NEXT,
        ["ArrowLeft"] = VIRTUAL_KEY.VK_LEFT, ["ArrowUp"] = VIRTUAL_KEY.VK_UP, ["ArrowRight"] = VIRTUAL_KEY.VK_RIGHT, ["ArrowDown"] = VIRTUAL_KEY.VK_DOWN,
    };

    /// <summary>修飾キーだけなら、Key は 0。使えない書き方と、担当した窓の外に効くもの（Alt+Tab など）は断る。</summary>
    public static Keys Read(string text)
    {
        var names = text == "+" ? ["+"] : text.EndsWith("++") ? [.. text[..^2].Split('+'), "+"] : text.Split('+');
        var last = names[^1];
        bool Has(string name) => names[..^1].Contains(name);
        var (shift, control, alt) = (Has("Shift"), Has("Control"), Has("Alt"));
        VIRTUAL_KEY key = 0;
        if (Named.TryGetValue(last, out var named))
            key = named;
        else if (last.Length is 2 or 3 && last[0] is 'F' && int.TryParse(last[1..], out var number) && number is >= 1 and <= 12)
            key = VIRTUAL_KEY.VK_F1 + (ushort)(number - 1);
        else if (last.Length == 1 && PInvoke.VkKeyScan(last[0]) is var scan and not -1)
            (key, shift) = ((VIRTUAL_KEY)(ushort)(scan & 0xFF), shift || (scan & 0x100) != 0 && !char.IsLetter(last[0]));
        var outside = key == VIRTUAL_KEY.VK_TAB && alt || key == VIRTUAL_KEY.VK_ESCAPE && (alt || control) || key == VIRTUAL_KEY.VK_SPACE && alt;
        return key == 0 || outside || names[..^1].Any(each => each is not ("Shift" or "Control" or "Alt")) ? throw new Refused("key") : new(shift, control, alt, key, last);
    }

    /// <summary>修飾キーの名前の並び。</summary>
    public static VIRTUAL_KEY[] Hold(IEnumerable<string> names) =>
        [.. names.Select(each => each switch { "Shift" => VIRTUAL_KEY.VK_SHIFT, "Control" => VIRTUAL_KEY.VK_CONTROL, _ => VIRTUAL_KEY.VK_MENU })];

    public VIRTUAL_KEY[] All => [.. Control ? new[] { VIRTUAL_KEY.VK_CONTROL } : [], .. Alt ? new[] { VIRTUAL_KEY.VK_MENU } : [], .. Shift ? new[] { VIRTUAL_KEY.VK_SHIFT } : [], Key];

    public override string ToString() => string.Concat(Control ? "Control+" : "", Alt ? "Alt+" : "", Shift ? "Shift+" : "", Last.Length == 1 ? Last.ToUpperInvariant() : Last);
}

/// <summary>このプロセスのいる画面（セッション）と、その子セッション。</summary>
static class Session
{
    public static unsafe uint Own { get; } = Find();

    static uint Find() => PInvoke.ProcessIdToSessionId((uint)Environment.ProcessId, out var found) ? found : throw new InvalidOperationException();

    /// <summary>この画面から開いた Child Session の番号。なければ null。</summary>
    public static uint? Child => PInvoke.WTSGetChildSessionId(out var found) && found != uint.MaxValue ? found : null;
}
