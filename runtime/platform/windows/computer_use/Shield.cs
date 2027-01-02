using System.Runtime.InteropServices;
using Windows.Win32;
using Windows.Win32.Foundation;
using Windows.Win32.UI.WindowsAndMessaging;

namespace ComputerUse;

/// <summary>
/// 操作の間、Child Session に入る、こちらの印（Input.Mark）のないマウスとキーの入力を捨てる。
/// ユーザーが Child Session を表示してマウスを動かすと、動かすのと押すのを一度に送っても間に入り、別の所を押してしまう。
/// Most を過ぎるか、このプロセスが終われば外れる。ユーザーの画面では付けられない。
/// </summary>
sealed class Shield : IDisposable
{
    const int Most = 8000;  // ユーザーを待たせる時間の上限（ミリ秒）

    static int seen;  // フックが見た、こちらの入力の数
    static Point? aim;  // こちらが最後にカーソルを動かした先
    static volatile bool missed, slipped;

    readonly HOOKPROC filter = Filter;  // 使われている間、片付けられないように持つ。
    readonly TaskCompletionSource<bool> ready = new();
    readonly System.Threading.Timer limit;
    readonly Thread pump;
    readonly int sent, before;
    volatile bool expired;
    uint thread;

    /// <summary>ユーザーの画面なら、付けずに断る。付けられないときも断る。</summary>
    public Shield()
    {
        Input.Check();
        (aim, missed, slipped) = (null, false, false);
        pump = new Thread(Run) { IsBackground = true, Priority = ThreadPriority.Highest };  // 返事が遅れると、Windows はフックを飛ばす。
        pump.Start();
        if (!ready.Task.Result)
            throw new Refused("blocked");
        limit = new(_ => { expired = true; Quit(); }, null, Most, Timeout.Infinite);
        (sent, before) = (Input.Sent, Volatile.Read(ref seen));
    }

    /// <summary>付けてから今まで、こちらの入力がすべてフックを通ったか。Windows は、返事の遅いフックを黙って飛ばすか外すので、数で確かめる。</summary>
    public bool Intact => !expired && SpinWait.SpinUntil(() => Volatile.Read(ref seen) - before >= Input.Sent - sent, 200);

    /// <summary>
    /// 狙いと違う所で、ボタンを押すかホイールを回したか。動かすのと押すのは続けて送る（Input.cs）ので、間に割り込まれなければ、位置は動かした先と同じになる。
    /// 飛ばされたフックがユーザーの動きを 1 回だけ通したときや、アプリがカーソルの動ける範囲を限っているときに、ずれる。Intact の後に見る。
    /// </summary>
    public bool Missed => missed;

    /// <summary>押した所は合っていて、離した所だけが違ったか。</summary>
    public bool Slipped => slipped;

    void Run()
    {
        thread = PInvoke.GetCurrentThreadId();
        using var module = PInvoke.GetModuleHandle((string?)null);
        using var mouse = PInvoke.SetWindowsHookEx(WINDOWS_HOOK_ID.WH_MOUSE_LL, filter, module, 0);
        using var keys = PInvoke.SetWindowsHookEx(WINDOWS_HOOK_ID.WH_KEYBOARD_LL, filter, module, 0);
        PInvoke.PeekMessage(out _, default, 0, 0, PEEK_MESSAGE_REMOVE_TYPE.PM_NOREMOVE);  // 終わりの合図を受け取れるように、先に列を作る。
        var both = !mouse.IsInvalid && !keys.IsInvalid;
        ready.SetResult(both);
        while (both && PInvoke.GetMessage(out _, default, 0, 0) > 0) ;  // 片方だけなら、付いた方もすぐに外す。
    }

    static LRESULT Filter(int code, WPARAM kind, LPARAM data)
    {
        if (code >= 0)
        {
            // MSLLHOOKSTRUCT と KBDLLHOOKSTRUCT の dwExtraInfo
            var mark = (nuint)Marshal.ReadIntPtr(data, kind.Value >= PInvoke.WM_MOUSEFIRST ? 24 : 16);
            if (mark is not (Input.Mark or Input.Trial))
                return new(1);
            if (mark == Input.Mark)
            {
                if (kind.Value >= PInvoke.WM_MOUSEFIRST)
                    Note((uint)kind.Value, new(Marshal.ReadInt32(data), Marshal.ReadInt32(data, 4)));  // MSLLHOOKSTRUCT の pt
                Interlocked.Increment(ref seen);
            }
        }
        return PInvoke.CallNextHookEx(default, code, kind, data);
    }

    static void Note(uint kind, Point at)
    {
        if (kind == PInvoke.WM_MOUSEMOVE)
            aim = at;
        else if (aim is { } to && (Math.Abs(at.X - to.X) > 1 || Math.Abs(at.Y - to.Y) > 1))
            if (kind is PInvoke.WM_LBUTTONUP or PInvoke.WM_RBUTTONUP)
                slipped = true;
            else
                missed = true;
    }

    void Quit()
    {
        if (pump.IsAlive)
            PInvoke.PostThreadMessage(thread, PInvoke.WM_QUIT, 0, 0);
    }

    public void Dispose()
    {
        limit.Dispose();
        Quit();
        pump.Join(1000);
    }
}
