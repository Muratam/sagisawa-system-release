using System.Collections.Concurrent;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;

namespace ComputerUse;

/// <summary>Child Session のトレイのアイコンと、ユーザーの画面に見せるアプリのアイコン。</summary>
static class Icons
{
    public const int Side = 32;  // アプリのアイコンの一辺（画素）

    static readonly ConcurrentDictionary<(string Path, int Index, DateTime Written), byte[]?> apps = [];

    /// <summary>process の実行ファイルのアイコン。</summary>
    public static byte[]? Of(uint process) => Apps.Path(process) is { } path ? At(path) : null;

    /// <summary>実行ファイルかアイコンのファイルの、index 番目のアイコン。32×32 の PNG。ファイルにないか、読めなければ null。</summary>
    public static byte[]? At(string path, int index = 0)
    {
        try
        {
            return apps.GetOrAdd((path, index, File.GetLastWriteTimeUtc(path)), _ => Read(path, index));
        }
        catch (Exception)  // 壊れたアイコンなど。1 つのために、一覧を断らない。
        {
            return null;
        }
    }

    static byte[]? Read(string path, int index)
    {
        using var icon = Icon.ExtractIcon(path, index, Side);
        if (icon is null)
            return null;
        using var bitmap = icon.ToBitmap();
        return Png(bitmap);
    }

    /// <summary>32×32 の PNG。trim なら、透明な余白を除いて大きく見せる。</summary>
    public static byte[] Png(Image picture, bool trim = false)
    {
        using var sized = new Bitmap(Side, Side);
        using (var graphics = Graphics.FromImage(sized))
        {
            graphics.InterpolationMode = InterpolationMode.HighQualityBicubic;
            graphics.PixelOffsetMode = PixelOffsetMode.HighQuality;
            graphics.DrawImage(picture, new Rectangle(0, 0, Side, Side), trim ? Drawn(picture) : new(Point.Empty, picture.Size), GraphicsUnit.Pixel);
        }
        using var data = new MemoryStream();
        sized.Save(data, ImageFormat.Png);
        return data.ToArray();
    }

    static Rectangle Drawn(Image picture)
    {
        using var copy = new Bitmap(picture.Width, picture.Height, PixelFormat.Format32bppArgb);
        using (var graphics = Graphics.FromImage(copy))
            graphics.DrawImage(picture, new Rectangle(Point.Empty, copy.Size));
        var pixels = new int[copy.Width * copy.Height];
        var all = copy.LockBits(new(Point.Empty, copy.Size), ImageLockMode.ReadOnly, copy.PixelFormat);
        System.Runtime.InteropServices.Marshal.Copy(all.Scan0, pixels, 0, pixels.Length);
        copy.UnlockBits(all);
        return Bounds(pixels, copy.Width);
    }

    /// <summary>見える所を囲む正方形。pixels は左上から並ぶ ARGB。どこも見えなければ全体。正方形は、絵の外にはみ出すことがある。</summary>
    static Rectangle Bounds(int[] pixels, int width)
    {
        const int Faint = 16;  // これより薄い（0〜255）と、見えないとみなす。
        var seen = Enumerable.Range(0, pixels.Length).Where(each => (pixels[each] >>> 24) >= Faint).ToList();
        if (seen.Count == 0)
            return new(0, 0, width, pixels.Length / width);
        var (left, right, top, bottom) = (seen.Min(each => each % width), seen.Max(each => each % width) + 1, seen[0] / width, seen[^1] / width + 1);
        var side = Math.Max(right - left, bottom - top);
        return new((left + right - side) / 2, (top + bottom - side) / 2, side, side);
    }

    /// <summary>Child Session の印。手前と奥に重なった 2 つの画面で、Web UI の screens（webui/shared/icons/Icon.tsx）と同じ絵。小さくても見えるように、手前は塗る。</summary>
    public static Bitmap Screens(int size)
    {
        var bitmap = new Bitmap(size, size);
        using var graphics = Graphics.FromImage(bitmap);
        graphics.PixelOffsetMode = PixelOffsetMode.HighQuality;
        graphics.SmoothingMode = SmoothingMode.AntiAlias;
        graphics.ScaleTransform(size / 16f, size / 16f);  // 以下は 16×16 での位置
        var color = Color.FromArgb(0x2f, 0x8f, 0xe0);  // 明るいトレイでも暗いトレイでも見える青
        using var brush = new SolidBrush(color);
        graphics.FillRectangles(brush, [new RectangleF(5, 1, 11, 2), new(5, 1, 2, 4), new(14, 1, 2, 9), new(13, 8, 3, 2)]);  // 奥の画面の、手前に隠れない縁
        graphics.FillRectangles(brush, [new RectangleF(0, 6, 12, 7), new(5, 13, 2, 1), new(3, 14, 6, 1)]);  // 手前の画面と台
        return bitmap;
    }
}
