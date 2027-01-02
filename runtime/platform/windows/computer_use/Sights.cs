using System.Text.Json.Serialization;
using Windows.Win32;
using Windows.Win32.Foundation;
using Windows.Win32.System.Threading;
using Windows.Win32.UI.WindowsAndMessaging;

namespace ComputerUse;

/// <summary>動いているプロセス。番号は使い回されるので、始まった時刻も合わせて見分ける。</summary>
readonly record struct Living(uint Process, long Born);

/// <summary>窓そのもの。ハンドルは使い回されるので、プロセスとスレッドと種類も合わせて見分ける。</summary>
readonly record struct Identity(long Handle, Living Program, uint Thread, string Class);

/// <summary>ディスプレイの範囲。Windows の仮想画面の座標なので、主なディスプレイの左や上では負になる。</summary>
readonly record struct Display(int X, int Y, int Width, int Height);

/// <summary>
/// 窓の、調べた時点の姿。Child Session の窓は、操作役（Hand.cs）が調べて、この形のまま窓口に渡す。
/// Inside は中身を持つプロセス。ストアアプリの枠は Windows のプロセスが持つので、Identity の方とは違う。分からなければ null。
/// Owners は、この窓を開いた窓、その窓を開いた窓、と順にたどったもの。分からなければ空。Loose は、開いた窓との関係が Windows に残らないことのあるメニューなどか。
/// Display は、Hidden なら null。そのときの X・Y は、画面の上での位置として当てにならない。
/// </summary>
sealed record Sight(Identity Identity, Living? Inside, App App, long[] Owners, bool Loose, string Title, int X, int Y, int Width, int Height, double Scale, string? Hidden, Display? Display)
{
    [JsonIgnore] public Rectangle Frame => new(X, Y, Width, Height);
}

/// <summary>このプロセスのいる画面にある窓を調べる。</summary>
sealed class Sights
{
    readonly Lock looking = new();  // 調べ直すのは 1 つずつ。
    Dictionary<Identity, Sight> last = [];

    /// <summary>手前から順。</summary>
    public List<Sight> Look()
    {
        using var one = looking.EnterScope();
        var handles = new List<HWND>();
        PInvoke.EnumWindows((handle, _) => { handles.Add(handle); return true; }, 0);
        var found = handles.Where(handle => Loose(handle) || Shown(handle)).Select(Identify).OfType<Identity>().Select(each => See(last.GetValueOrDefault(each), each)).ToList();
        found.RemoveAll(each => each.Loose && !found.Any(other => other.Identity.Thread == each.Identity.Thread && !other.Loose));
        last = found.ToDictionary(each => each.Identity);
        return found;
    }

    static Sight See(Sight? old, Identity identity)
    {
        var window = (HWND)(nint)identity.Handle;
        var inside = identity.Class == Surface.StoreFrame ? Inside(window, identity.Program.Process) : identity.Program;
        // ストアアプリの中身は、最小化すると枠から外れる。前に見た中身のプロセスが動いていれば、同じ窓とみなす。
        if (inside is null && old?.Inside is { } before && Started(before.Process) == before)
            inside = before;
        var app = old is not null && old.Inside == inside ? old.App : inside is { } program ? Apps.Of(window, program.Process) : Apps.Unknown;
        var (frame, hidden) = (Surface.Frame(window), Surface.Hidden(window));
        return new(identity, inside, app, [.. Owners(window)], Loose(window), Title(window), frame.X, frame.Y, frame.Width, frame.Height, Surface.Scale(window), hidden, hidden is null ? Surface.Display(window) : null);
    }

    /// <summary>この窓を開いた窓。関係の残らないメニューなどは、前面にならないので、同じスレッドで使われている窓が開いたとみなす。手前の窓だと、いつも最前面にある別の文書と取り違える。</summary>
    static IEnumerable<long> Owners(HWND window)
    {
        var opener = PInvoke.GetWindow(window, GET_WINDOW_CMD.GW_OWNER);
        if (opener.IsNull && Loose(window) && Surface.Active(window) is var active && Surface.Plain(active))
            opener = active;
        for (var next = opener; !next.IsNull; next = PInvoke.GetWindow(next, GET_WINDOW_CMD.GW_OWNER))
            yield return (nint)next;
    }

    static string Title(HWND window)
    {
        Span<char> text = stackalloc char[512];
        return new string(text[..PInvoke.InternalGetWindowText(window, text)]);  // 相手に尋ねないので、固まっていても止まらない。
    }

    /// <summary>ユーザーが切り替えて使う窓か、そこから開いた窓。タスクバーやデスクトップなど、Windows の部品は含めない。</summary>
    public static bool Shown(HWND window)
    {
        if (!PInvoke.IsWindowVisible(window))
            return false;
        if (!PInvoke.GetWindow(window, GET_WINDOW_CMD.GW_OWNER).IsNull)
            return true;
        return !Style(window).HasFlag(WINDOW_EX_STYLE.WS_EX_TOOLWINDOW) && Surface.Class(window) is not ("Progman" or "WorkerW") && !Surface.Frame(window).IsEmpty;
    }

    /// <summary>
    /// 開いた窓との関係が Windows に残らないことのある、メニューやツールチップか。標準のメニューとコンボボックスの一覧、WPF などの前面にならない窓、アプリが独自に作るメニュー。
    /// 標準のメニューの下の段には持ち主があるが、アプリが隠し持つ窓のこともある。
    /// </summary>
    public static bool Loose(HWND window) =>
        PInvoke.IsWindowVisible(window) && !Surface.Frame(window).IsEmpty && (Surface.Class(window) == "#32768" || PInvoke.GetWindow(window, GET_WINDOW_CMD.GW_OWNER).IsNull
            && (Surface.Class(window) == "ComboLBox" || Style(window).HasFlag(WINDOW_EX_STYLE.WS_EX_NOACTIVATE) || Dropped(window)));

    /// <summary>
    /// 持ち主のない、独自のメニューか。枠のない最前面の窓のうち、タスクバーに出ないもの（JUCE など）と、影と後ろの保存の印がそろうもの（裏で開いた WinForms のメニュー）。
    /// 別の文書の窓は、枠がなくてもタスクバーに出るので入らない。JUCE のメニューの影とツールチップも同じ形の窓だが、クリックを後ろに通すので外す。
    /// </summary>
    static bool Dropped(HWND window)
    {
        const uint Shadow = 0x20000, SaveBits = 0x800;  // CS_DROPSHADOW、CS_SAVEBITS
        if (!Surface.Bare(window) || !Style(window).HasFlag(WINDOW_EX_STYLE.WS_EX_TOPMOST))
            return false;
        return (PInvoke.GetClassLong(window, GET_CLASS_LONG_INDEX.GCL_STYLE) & (Shadow | SaveBits)) == (Shadow | SaveBits)
            || Style(window).HasFlag(WINDOW_EX_STYLE.WS_EX_TOOLWINDOW) && !Style(window).HasFlag(WINDOW_EX_STYLE.WS_EX_TRANSPARENT) && !Passing(window);
    }

    /// <summary>真ん中のクリックを後ろに通す窓か。通すかはアプリが決めるので、尋ねる。すぐに答えなければ、通さないとみなす。</summary>
    static unsafe bool Passing(HWND window)
    {
        const uint Answer = 100;  // 待つ時間（ミリ秒）
        var frame = Surface.Frame(window);
        var (x, y) = (frame.X + frame.Width / 2, frame.Y + frame.Height / 2);
        nuint found = 0;
        return PInvoke.SendMessageTimeout(window, PInvoke.WM_NCHITTEST, 0, (y << 16) | (x & 0xFFFF), SEND_MESSAGE_TIMEOUT_FLAGS.SMTO_ABORTIFHUNG, Answer, &found) != 0 && (int)found == PInvoke.HTTRANSPARENT;
    }

    static WINDOW_EX_STYLE Style(HWND window) => (WINDOW_EX_STYLE)PInvoke.GetWindowLong(window, WINDOW_LONG_PTR_INDEX.GWL_EXSTYLE);

    /// <summary>前に調べた窓が、中身のプロセスも変わらずに、まだあるか。</summary>
    public static bool Still(Identity identity, Living inside)
    {
        var window = (HWND)(nint)identity.Handle;
        return Identify(window) == identity && (identity.Class != Surface.StoreFrame || (Inside(window, identity.Program.Process) ?? inside) == inside);  // ストアアプリの中身は、最小化すると枠から外れる。
    }

    static unsafe Identity? Identify(HWND window)
    {
        uint process;
        var thread = PInvoke.GetWindowThreadProcessId(window, &process);
        return thread != 0 && Started(process) is { } program ? new Identity((nint)window, program, thread, Surface.Class(window)) : null;
    }

    /// <summary>ストアアプリの枠（frame は枠のプロセス）の中身を持つプロセス。</summary>
    static unsafe Living? Inside(HWND window, uint frame)
    {
        var children = new List<HWND>();
        PInvoke.EnumChildWindows(window, (child, _) => { children.Add(child); return true; }, 0);
        foreach (var child in children)
        {
            uint process;
            if (PInvoke.GetWindowThreadProcessId(child, &process) != 0 && process != frame)
                return Started(process);
        }
        return null;
    }

    /// <summary>今その番号で動いているプロセス。終わった後も、誰かがハンドルを持つ間は開けるので、終了コードも見る。</summary>
    public static Living? Started(uint process)
    {
        const uint StillActive = 259;
        using var opened = PInvoke.OpenProcess_SafeHandle(PROCESS_ACCESS_RIGHTS.PROCESS_QUERY_LIMITED_INFORMATION, false, process);
        return !opened.IsInvalid && PInvoke.GetExitCodeProcess(opened, out var code) && code == StillActive && PInvoke.GetProcessTimes(opened, out var born, out _, out _, out _)
            ? new Living(process, ((long)born.dwHighDateTime << 32) | (uint)born.dwLowDateTime) : null;
    }
}
