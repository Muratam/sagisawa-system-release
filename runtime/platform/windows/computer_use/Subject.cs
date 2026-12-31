using ComputerUse.Media;
using Windows.Win32.Foundation;

namespace ComputerUse;

/// <summary>
/// 配信のために取り続けている窓 1 つ。窓と同じ画面のプロセスで使う。
/// Windows は、最小化や撮影の禁止を知らせず、前の絵を残す。そこで、絵を渡す直前に毎回、窓の状態を確かめる。
/// </summary>
sealed class Subject(Gpu gpu, Taken taken) : IDisposable
{
    Grab? grab;
    bool failed;

    /// <summary>最後に Take を呼んだときの様子。</summary>
    public SourceState State { get; private set; } = new(taken.Key, "starting");

    /// <summary>今の絵。使えないか、まだ届いていなければ null。次に呼ぶまで使える。</summary>
    public Picture? Take(out bool fresh)
    {
        fresh = false;
        var window = (HWND)(nint)taken.Identity.Handle;
        var why = failed ? "failed" : !Sights.Still(taken.Identity, taken.Inside) ? "gone" : Surface.Guarded(window) ? "restricted" : Surface.Hidden(window) is "minimized" or "hidden" ? "minimized" : null;
        if (why is not null)
        {
            if (why != "minimized")
                Drop();  // 禁じる前の絵を、解けた後にも出さない。
            State = new(taken.Key, "unavailable", why);
            return null;
        }
        try
        {
            grab ??= new Grab(gpu, (nint)window);
        }
        catch (Exception) when (!gpu.Lost)  // Windows が、この窓の取得を断った。番号ごとに違う例外になる。
        {
            failed = true;
            return Take(out fresh);
        }
        var picture = grab.Take(out fresh);
        State = picture is { } now ? new(taken.Key, "running", null, now.Width, now.Height) : new(taken.Key, "starting");
        return picture;
    }

    void Drop()
    {
        grab?.Dispose();
        grab = null;
    }

    public void Dispose() => Drop();
}
