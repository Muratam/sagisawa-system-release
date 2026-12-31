using System.Runtime.InteropServices;
using Windows.Win32;
using Windows.Win32.Foundation;
using Windows.Win32.Graphics.Dwm;
using Windows.Win32.Graphics.Gdi;
using Windows.Win32.UI.HiDpi;
using Windows.Win32.UI.WindowsAndMessaging;

namespace ComputerUse;

/// <summary>窓の見た目の状態と座標。座標はどれも、窓の見える枠（Frame）の左上から数えた実際の画素で、撮影した画像の画素と同じ。</summary>
static class Surface
{
    public const string StoreFrame = "ApplicationFrameWindow";  // ストアアプリの枠の種類
    const uint Answer = 1000;  // 相手の窓が動いているかを確かめるときに待つ時間（ミリ秒）

    /// <summary>画面の上での位置。影や見えない縁は含めない。</summary>
    public static unsafe Rectangle Frame(HWND window)
    {
        RECT found = default;
        PInvoke.DwmGetWindowAttribute(window, DWMWINDOWATTRIBUTE.DWMWA_EXTENDED_FRAME_BOUNDS, &found, (uint)sizeof(RECT));
        return Rectangle.FromLTRB(found.left, found.top, found.right, found.bottom);
    }

    /// <summary>窓のあるディスプレイの、タスクバーも含む全体の範囲。原点は Frame と同じ。なければ null。</summary>
    public static unsafe Display? Display(HWND window)
    {
        var found = new MONITORINFO { cbSize = (uint)sizeof(MONITORINFO) };
        if (!PInvoke.GetMonitorInfo(PInvoke.MonitorFromWindow(window, MONITOR_FROM_FLAGS.MONITOR_DEFAULTTONULL), ref found))
            return null;
        var area = found.rcMonitor;
        return new(area.left, area.top, area.right - area.left, area.bottom - area.top);
    }

    /// <summary>窓のある画面の表示倍率（1.25 など）。</summary>
    public static double Scale(HWND window) =>
        PInvoke.GetDpiForMonitor(PInvoke.MonitorFromWindow(window, MONITOR_FROM_FLAGS.MONITOR_DEFAULTTONEAREST), MONITOR_DPI_TYPE.MDT_EFFECTIVE_DPI, out var dpi, out _).Succeeded
            ? dpi / 96.0 : 1;

    /// <summary>今の姿を見られない理由。なければ null。</summary>
    public static unsafe string? Hidden(HWND window)
    {
        if (!PInvoke.IsWindowVisible(window))
            return "hidden";
        if (PInvoke.IsIconic(window))
            return "minimized";
        int cloaked = 0;
        PInvoke.DwmGetWindowAttribute(window, DWMWINDOWATTRIBUTE.DWMWA_CLOAKED, &cloaked, sizeof(int));
        if (cloaked != 0 && Class(window) == StoreFrame)  // ストアアプリは、見えない間は止まる。
            return "hidden";
        if (PInvoke.MonitorFromWindow(window, MONITOR_FROM_FLAGS.MONITOR_DEFAULTTONULL).IsNull)  // 画面の外では、描き直さないアプリがある。
            return "offscreen";
        return null;
    }

    /// <summary>今の姿を撮れなければ断る。</summary>
    public static void Check(HWND window)
    {
        if (Hidden(window) is { } reason)
            throw new Refused(reason);
        if (Guarded(window))
            throw new Refused("protected");
        Alive(window);
    }

    /// <summary>アプリが撮影を禁じた窓か。</summary>
    public static bool Guarded(HWND window) => PInvoke.GetWindowDisplayAffinity(window, out var affinity) && affinity != 0;

    /// <summary>相手が固まっていれば断る。何もしないメッセージを送り、返事を短く待つ。</summary>
    public static unsafe void Alive(HWND window)
    {
        if (PInvoke.SendMessageTimeout(window, PInvoke.WM_NULL, 0, 0, SEND_MESSAGE_TIMEOUT_FLAGS.SMTO_ABORTIFHUNG, Answer) != 0)
            return;
        throw new Refused(Marshal.GetLastPInvokeError() == (int)WIN32_ERROR.ERROR_INVALID_WINDOW_HANDLE ? "gone" : "hung");
    }

    /// <summary>この窓と同じプロセスの、見えている窓。</summary>
    public static HashSet<nint> Siblings(HWND window)
    {
        var found = new HashSet<nint>();
        PInvoke.EnumWindows((each, _) =>
        {
            if (PInvoke.IsWindowVisible(each) && Same(each, window))
                found.Add(each);
            return true;
        }, 0);
        return found;
    }

    /// <summary>本人の入力が今届く部品。なければ、その窓。</summary>
    public static unsafe HWND Focus()
    {
        var found = new GUITHREADINFO { cbSize = (uint)sizeof(GUITHREADINFO) };
        return PInvoke.GetGUIThreadInfo(0, ref found) ? found.hwndFocus.IsNull ? found.hwndActive : found.hwndFocus : default;
    }

    /// <summary>重なりの順で、すぐ上にある別のアプリの窓。同じアプリの見えない窓は、この窓と一緒に動くので飛ばす。</summary>
    public static HWND Above(HWND window)
    {
        var above = window;
        do
            above = PInvoke.GetWindow(above, GET_WINDOW_CMD.GW_HWNDPREV);
        while (!above.IsNull && Same(above, window));
        return above;
    }

    /// <summary>重なりの順を above のすぐ下に戻す。標準のボタンは、押されると自分の窓を上に出すことがある。本人が今使っている窓なら、そのままにする。</summary>
    public static void Settle(HWND window, HWND above)
    {
        if (!above.IsNull && Above(window) != above && !Same(Focus(), window))
            PInvoke.SetWindowPos(window, above, 0, 0, 0, 0, SET_WINDOW_POS_FLAGS.SWP_NOMOVE | SET_WINDOW_POS_FLAGS.SWP_NOSIZE | SET_WINDOW_POS_FLAGS.SWP_NOACTIVATE | SET_WINDOW_POS_FLAGS.SWP_ASYNCWINDOWPOS);
    }

    /// <summary>画面の上の点で、一番手前にある窓。</summary>
    public static HWND At(Point point) => Top(PInvoke.WindowFromPoint(point));

    /// <summary>キーの届く窓か。メニューなどは前面にならず、開いた窓に届いたキーを受ける。</summary>
    public static bool Front(HWND window)
    {
        var front = PInvoke.GetForegroundWindow();
        return front == window || Sights.Loose(window) && Thread(front) == Thread(window);
    }

    /// <summary>窓を前面に出す。最小化していれば戻す。本人の画面では使わない（呼ぶのは Touches.cs だけ）。</summary>
    public static void Raise(HWND window)
    {
        if (PInvoke.IsIconic(window))
            PInvoke.ShowWindow(window, SHOW_WINDOW_CMD.SW_RESTORE);
        if (Sights.Loose(window))  // メニューを前面にすると、閉じる。
            return;
        // 前面の窓と入力をつないでいる間は、前面を替えられる。
        var (own, front) = (PInvoke.GetCurrentThreadId(), Thread(PInvoke.GetForegroundWindow()));
        var joined = front != 0 && front != own && PInvoke.AttachThreadInput(own, front, true);
        PInvoke.SetForegroundWindow(window);
        PInvoke.BringWindowToTop(window);
        if (joined)
            PInvoke.AttachThreadInput(own, front, false);
        for (var due = Environment.TickCount64 + 500; !Front(window) && Environment.TickCount64 < due; System.Threading.Thread.Sleep(20)) ;
    }

    static unsafe uint Thread(HWND window) => PInvoke.GetWindowThreadProcessId(window, null);

    /// <summary>Windows の標準のメニューを開いた窓。window がそのメニューでなければ null。</summary>
    public static unsafe HWND MenuOwner(HWND window)
    {
        var found = new GUITHREADINFO { cbSize = (uint)sizeof(GUITHREADINFO) };
        return Class(window) == "#32768" && PInvoke.GetGUIThreadInfo(Thread(window), ref found) ? found.hwndMenuOwner : default;
    }

    /// <summary>known と同じスレッドに、known にない、メニューなどではない窓が見えているか。一覧に出さない小さな窓も数える。</summary>
    public static bool Beside(HWND[] known) => Siblings(known[0]).Select(each => (HWND)each).Any(each => Thread(each) == Thread(known[0]) && !known.Contains(each) && !Sights.Loose(each) && !Frame(each).IsEmpty && Class(each) != "SysShadow");  // メニューの影も、窓になっている。

    /// <summary>本人に見えている、メニューなどではない窓か。</summary>
    public static bool Plain(HWND window) => Sights.Shown(window) && !Sights.Loose(window);

    /// <summary>タイトルバーのない窓か。</summary>
    public static bool Bare(HWND window) => ((WINDOW_STYLE)PInvoke.GetWindowLong(window, WINDOW_LONG_PTR_INDEX.GWL_STYLE) & WINDOW_STYLE.WS_CAPTION) != WINDOW_STYLE.WS_CAPTION;

    /// <summary>窓のアプリの名前。</summary>
    public static unsafe string App(HWND window)
    {
        uint process;
        return PInvoke.GetWindowThreadProcessId(window, &process) == 0 ? Texts.UnknownApp : Apps.Of(window, process).Name;
    }

    /// <summary>窓の中の物なら、一番外の窓。</summary>
    public static HWND Top(HWND window) => PInvoke.GetAncestor(window, GET_ANCESTOR_FLAGS.GA_ROOT);

    /// <summary>同じプロセスの窓か。</summary>
    public static unsafe bool Same(HWND one, HWND other)
    {
        uint first, second;
        return PInvoke.GetWindowThreadProcessId(one, &first) != 0 && PInvoke.GetWindowThreadProcessId(other, &second) != 0 && first == second;
    }

    public static unsafe string Class(HWND window)
    {
        Span<char> name = stackalloc char[256];
        return new string(name[..PInvoke.GetClassName(window, name)]);
    }
}
