using System.Diagnostics;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.WindowsRuntime;
using Windows.Graphics.Capture;
using Windows.Graphics.DirectX;
using Windows.Graphics.DirectX.Direct3D11;
using Windows.Graphics.Imaging;
using Windows.Win32;
using Windows.Win32.Foundation;
using Windows.Win32.Graphics.Direct3D;
using Windows.Win32.Graphics.Direct3D11;
using Windows.Win32.Graphics.Dxgi;
using Windows.Win32.System.WinRT.Graphics.Capture;
using WinRT;

namespace ComputerUse;

/// <summary>Windows.Graphics.Capture で窓を撮る。前面化・復元・サイズ変更はしない。今の姿を撮れないときは、画像を返さず断る。</summary>
static class Capture
{
    public const int First = 1500;  // 最初の画像を待つ時間（ミリ秒）
    const int Quiet = 200;  // 変化がこれだけ続けて止まれば、落ち着いたとみなす。
    const int Side = 8000;  // 画像の一辺の上限（画素）。会話が開ける大きさ
    const int Most = 3 * 1024 * 1024;  // 画像のファイルの上限（バイト）。同上

    public static readonly Lazy<IDirect3DDevice> Device = new(Open);

    /// <summary>area は窓の中の範囲（Surface.Frame の左上から数えた画素）。null なら全体。still なら、変化が止まるまで wait ミリ秒を上限に待つ。</summary>
    public static object Take(HWND window, Rectangle? area, int zoom, bool still, int wait)
    {
        Surface.Check(window);
        var (picture, settled) = Shoot(window, area, still, wait);
        Surface.Check(window);  // 待つ間に最小化されると、前の画像のまま止まる。
        using (picture)
        {
            var place = area ?? new Rectangle(Point.Empty, picture.Size);
            var (data, format, scale) = Encode(picture, zoom);
            return new
            {
                image = data, format, x = place.X, y = place.Y, width = picture.Width, height = picture.Height, zoom = scale, scale = Surface.Scale(window),
                still = still ? settled : (bool?)null,
            };
        }
    }

    /// <summary>変化が止まるまで、wait ミリ秒を上限に待つ。止まったら真。</summary>
    public static bool Settled(HWND window, int wait)
    {
        Surface.Check(window);
        var (picture, settled) = Shoot(window, null, true, wait);
        picture.Dispose();
        return settled;
    }

    static (Bitmap, bool) Shoot(HWND window, Rectangle? area, bool still, int wait)
    {
        var item = Item(window);
        while (true)
        {
            var size = item.Size;
            using var pool = Direct3D11CaptureFramePool.CreateFreeThreaded(Device.Value, DirectXPixelFormat.B8G8R8A8UIntNormalized, 2, size);
            using var session = Begin(pool, item);
            if (Settle(pool, size, area, still, wait) is { } found)
                return found;
            // 撮る間に窓の大きさが変わった。新しい大きさで撮り直す。
        }
    }

    public static GraphicsCaptureSession Begin(Direct3D11CaptureFramePool pool, GraphicsCaptureItem item)
    {
        var session = pool.CreateCaptureSession(item);
        session.IsCursorCaptureEnabled = false;
        session.IsBorderRequired = false;  // ユーザーの画面で、窓の周りに黄色い枠を出さない。
        session.StartCapture();
        return session;
    }

    /// <summary>画像は、変化があったときだけ届く。大きさが変わったら null。</summary>
    static (Bitmap, bool)? Settle(Direct3D11CaptureFramePool pool, Windows.Graphics.SizeInt32 size, Rectangle? area, bool still, int wait)
    {
        Bitmap? last = null;
        var clock = Stopwatch.StartNew();
        var changed = 0L;
        while (true)
        {
            using (var frame = pool.TryGetNextFrame())
            {
                if (frame is null)
                    Thread.Sleep(5);
                else if (frame.ContentSize != size)
                {
                    last?.Dispose();
                    return null;
                }
                else
                {
                    var next = Read(frame, area);
                    if (last is null || !Same(last, next))
                        changed = clock.ElapsedMilliseconds;
                    last?.Dispose();
                    last = next;
                }
            }
            var now = clock.ElapsedMilliseconds;
            if (last is null)
            {
                if (now > First)
                    throw new Refused("no_image");
            }
            else if (!still || now - changed >= Quiet)
                return (last, true);
            else if (now > wait)
                return (last, false);
        }
    }

    public static Bitmap Read(Direct3D11CaptureFrame frame, Rectangle? area)
    {
        using var source = SoftwareBitmap.CreateCopyFromSurfaceAsync(frame.Surface, BitmapAlphaMode.Premultiplied).AsTask().GetAwaiter().GetResult();
        var (width, height) = (source.PixelWidth, source.PixelHeight);
        var place = area ?? new Rectangle(0, 0, width, height);
        if (!new Rectangle(0, 0, width, height).Contains(place))
            throw new Refused("area", new { width, height });
        var data = new byte[width * height * 4];
        source.CopyToBuffer(data.AsBuffer());
        var picture = new Bitmap(place.Width, place.Height, PixelFormat.Format32bppRgb);
        var lines = picture.LockBits(new Rectangle(Point.Empty, place.Size), ImageLockMode.WriteOnly, picture.PixelFormat);
        for (var y = 0; y < place.Height; y++)
            Marshal.Copy(data, ((place.Y + y) * width + place.X) * 4, lines.Scan0 + y * lines.Stride, place.Width * 4);
        picture.UnlockBits(lines);
        return picture;
    }

    public static unsafe bool Same(Bitmap one, Bitmap other)
    {
        var all = new Rectangle(Point.Empty, one.Size);
        var (a, b) = (one.LockBits(all, ImageLockMode.ReadOnly, one.PixelFormat), other.LockBits(all, ImageLockMode.ReadOnly, other.PixelFormat));
        var size = a.Stride * a.Height;
        var same = new ReadOnlySpan<byte>((void*)a.Scan0, size).SequenceEqual(new ReadOnlySpan<byte>((void*)b.Scan0, size));
        one.UnlockBits(a);
        other.UnlockBits(b);
        return same;
    }

    /// <summary>同じ大きさの 2 枚で、違いのある範囲。なければ null。</summary>
    public static unsafe Rectangle? Difference(Bitmap one, Bitmap other)
    {
        var all = new Rectangle(Point.Empty, one.Size);
        var (a, b) = (one.LockBits(all, ImageLockMode.ReadOnly, one.PixelFormat), other.LockBits(all, ImageLockMode.ReadOnly, other.PixelFormat));
        var (left, top, right, bottom) = (int.MaxValue, -1, -1, -1);
        for (var y = 0; y < all.Height; y++)
        {
            var line = new ReadOnlySpan<int>((int*)(a.Scan0 + y * a.Stride), all.Width);
            var against = new ReadOnlySpan<int>((int*)(b.Scan0 + y * b.Stride), all.Width);
            var same = line.CommonPrefixLength(against);
            if (same == all.Width)
                continue;
            var end = all.Width - 1;
            while (line[end] == against[end])
                end--;
            (left, right, bottom) = (Math.Min(left, same), Math.Max(right, end), y);
            if (top < 0)
                top = y;
        }
        one.UnlockBits(a);
        other.UnlockBits(b);
        return top < 0 ? null : Rectangle.FromLTRB(left, top, right + 1, bottom + 1);
    }

    /// <summary>拡大し、会話が開ける大きさに収める。scale は実際の倍率。</summary>
    static (string Data, string Format, double Scale) Encode(Bitmap picture, int zoom)
    {
        var scale = Math.Min(zoom, (double)Side / Math.Max(picture.Width, picture.Height));
        while (true)
        {
            using var sized = scale == 1 ? null : Resize(picture, scale);
            var shown = sized ?? picture;
            foreach (var (format, quality) in new[] { ("png", 0), ("jpg", 90), ("jpg", 75) })
            {
                using var file = quality == 0 ? new MemoryStream() : Jpeg(shown, quality);
                if (quality == 0)
                    shown.Save(file, ImageFormat.Png);
                if (file.Length <= Most)
                    return (Convert.ToBase64String(file.GetBuffer(), 0, (int)file.Length), format, scale);
            }
            scale /= 2;
        }
    }

    public static MemoryStream Jpeg(Bitmap picture, int quality)
    {
        var file = new MemoryStream();
        using var options = new EncoderParameters(1);
        options.Param[0] = new EncoderParameter(Encoder.Quality, (long)quality);
        picture.Save(file, ImageCodecInfo.GetImageEncoders().First(each => each.FormatID == ImageFormat.Jpeg.Guid), options);
        return file;
    }

    public static Bitmap Resize(Bitmap picture, double scale)
    {
        var sized = new Bitmap(Math.Max(1, (int)(picture.Width * scale)), Math.Max(1, (int)(picture.Height * scale)), PixelFormat.Format32bppRgb);
        using var graphics = Graphics.FromImage(sized);
        graphics.InterpolationMode = InterpolationMode.HighQualityBicubic;
        graphics.PixelOffsetMode = PixelOffsetMode.Half;
        using var edge = new ImageAttributes();
        edge.SetWrapMode(WrapMode.TileFlipXY);  // 端が暗くにじまないようにする。
        graphics.DrawImage(picture, new Rectangle(Point.Empty, sized.Size), 0, 0, picture.Width, picture.Height, GraphicsUnit.Pixel, edge);
        return sized;
    }

    public static unsafe GraphicsCaptureItem Item(HWND window)
    {
        var id = new Guid("79C3F95B-31F7-4EC2-A464-632EF5D30760");  // IGraphicsCaptureItem
        var factory = GraphicsCaptureItem.As<IGraphicsCaptureItemInterop>();
        factory.CreateForWindow(window, &id, out var found);
        try
        {
            return GraphicsCaptureItem.FromAbi((nint)found);
        }
        finally
        {
            Marshal.Release((nint)found);
        }
    }

    static unsafe IDirect3DDevice Open()
    {
        ID3D11Device? device = null;
        foreach (var kind in new[] { D3D_DRIVER_TYPE.D3D_DRIVER_TYPE_HARDWARE, D3D_DRIVER_TYPE.D3D_DRIVER_TYPE_WARP })  // GPU が使えなければ CPU で撮る。
            if (PInvoke.D3D11CreateDevice(null, kind, HMODULE.Null, D3D11_CREATE_DEVICE_FLAG.D3D11_CREATE_DEVICE_BGRA_SUPPORT, null, 0, PInvoke.D3D11_SDK_VERSION, out device, null, out _).Succeeded)
                break;
        PInvoke.CreateDirect3D11DeviceFromDXGIDevice((IDXGIDevice)device!, out var made).ThrowOnFailure();
        var pointer = Marshal.GetIUnknownForObject(made);
        try
        {
            return MarshalInterface<IDirect3DDevice>.FromAbi(pointer);
        }
        finally
        {
            Marshal.Release(pointer);
        }
    }
}
