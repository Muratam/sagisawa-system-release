using Windows.Graphics;
using Windows.Graphics.Capture;
using Windows.Graphics.DirectX;
using Windows.Win32.Foundation;

namespace ComputerUse;

/// <summary>操作の前後の姿を比べるために、窓を撮り続ける。画像は、変化があったときだけ届く。</summary>
sealed class Film : IDisposable
{
    readonly Rectangle? area;
    readonly Direct3D11CaptureFramePool pool;
    readonly GraphicsCaptureSession session;
    SizeInt32 size;
    bool resized;  // Mark の後に、大きさが変わった。
    Bitmap? before, last;
    long moved = Environment.TickCount64;  // 最後に変化した時刻

    Film(HWND window, Rectangle? area)
    {
        this.area = area;
        Surface.Check(window);
        var item = Capture.Item(window);
        size = item.Size;
        pool = Direct3D11CaptureFramePool.CreateFreeThreaded(Capture.Device.Value, DirectXPixelFormat.B8G8R8A8UIntNormalized, 2, size);
        session = Capture.Begin(pool, item);
    }

    /// <summary>area は比べる範囲。指定がなければ窓の全体で、撮れない窓なら null を返す。</summary>
    public static Film? Open(HWND window, Rectangle? area)
    {
        Film? film = null;
        try
        {
            film = new Film(window, area);
            for (var due = Environment.TickCount64 + Capture.First; film.last is null; Thread.Sleep(5))
            {
                film.Pull();
                if (film.last is null && Environment.TickCount64 > due)
                    throw new Refused("no_image");
            }
            return film;
        }
        catch (Refused)
        {
            film?.Dispose();
            if (area is null)
                return null;
            throw;
        }
    }

    /// <summary>届いている画像を取り込む。</summary>
    void Pull()
    {
        while (pool.TryGetNextFrame() is { } frame)
            using (frame)
            {
                if (frame.ContentSize != size)
                {
                    (size, resized) = (frame.ContentSize, true);
                    pool.Recreate(Capture.Device.Value, DirectXPixelFormat.B8G8R8A8UIntNormalized, 2, size);
                    moved = Environment.TickCount64;
                    continue;
                }
                Bitmap next;
                try
                {
                    next = Capture.Read(frame, area);
                }
                catch (Refused) when (last is not null)  // 縮んで、範囲がはみ出した。
                {
                    continue;
                }
                if (last is null || !Capture.Same(last, next))
                    moved = Environment.TickCount64;
                if (last != before)
                    last?.Dispose();
                last = next;
            }
    }

    /// <summary>変化が quiet ミリ秒止まっているか。</summary>
    public bool Still(int quiet)
    {
        Pull();
        return Environment.TickCount64 - moved >= quiet;
    }

    /// <summary>今の姿を、操作の前として覚える。</summary>
    public void Mark()
    {
        Pull();
        (before, resized) = (last, false);
    }

    /// <summary>Mark の後に変わった範囲。窓の左上から数えた画素。変わっていなければ null。</summary>
    public Rectangle? Changed()
    {
        Pull();
        var start = area?.Location ?? Point.Empty;
        if (resized || before!.Size != last!.Size)
            return new Rectangle(start, last!.Size);
        if (before == last || Capture.Difference(before, last) is not { } found)
            return null;
        found.Offset(start);
        return found;
    }

    public void Dispose()
    {
        session.Dispose();
        pool.Dispose();
        if (before != last)
            before?.Dispose();
        last?.Dispose();
    }
}
