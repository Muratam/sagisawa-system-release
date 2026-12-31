using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Drawing.Text;

namespace ComputerUse;

/// <summary>トレイのアイコン。絵と見せ方を Chrome の拡張（runtime/chrome/extension/status.js の draw）にそろえる。</summary>
static class TrayIcon
{
    static readonly Dictionary<(bool Connected, int Waiting), Icon> drawn = [];  // Icon.FromHandle のアイコンは自動では解放されないので、同じ見た目は使い回す。

    /// <summary>窓に付ける、絵だけのアイコン。</summary>
    public static readonly Icon Window = Convert(Draw(SystemInformation.IconSize.Width, gray: false, lamp: false, waiting: 0));

    public static Icon Get(bool connected, int waiting)
    {
        if (!drawn.TryGetValue((connected, waiting), out var icon))
            drawn[(connected, waiting)] = icon = Convert(Draw(SystemInformation.SmallIconSize.Width, gray: !connected, lamp: connected && waiting == 0, waiting));
        return icon;
    }

    static Icon Convert(Bitmap bitmap)
    {
        using (bitmap)
            return Icon.FromHandle(bitmap.GetHicon());
    }

    public static Bitmap Draw(int size, bool gray, bool lamp, int waiting)
    {
        var bitmap = new Bitmap(size, size);
        using var graphics = Graphics.FromImage(bitmap);
        graphics.InterpolationMode = InterpolationMode.HighQualityBicubic;
        graphics.PixelOffsetMode = PixelOffsetMode.HighQuality;
        graphics.SmoothingMode = SmoothingMode.AntiAlias;
        using var attributes = new ImageAttributes();
        attributes.SetWrapMode(WrapMode.TileFlipXY);  // 縮めたときに、縁が透けないようにする。
        if (gray)
        {
            // status.js の grayscale(1) contrast(0.5) brightness(1.3) と同じ。
            const float red = 0.2126f * 0.65f, green = 0.7152f * 0.65f, blue = 0.0722f * 0.65f, lift = 0.325f;
            attributes.SetColorMatrix(new ColorMatrix([[red, red, red, 0, 0], [green, green, green, 0, 0], [blue, blue, blue, 0, 0], [0, 0, 0, 1, 0], [lift, lift, lift, 0, 1]]));
        }
        using var picture = Picture(size);
        graphics.DrawImage(picture, new Rectangle(0, 0, size, size), 0, 0, picture.Width, picture.Height, GraphicsUnit.Pixel, attributes);
        if (lamp)
        {
            var outer = size * 0.22f;
            Dot(Color.White, outer);
            Dot(Color.FromArgb(0x1f, 0xb1, 0x41), outer - size / 16f);
            void Dot(Color color, float radius)
            {
                using var brush = new SolidBrush(color);
                graphics.FillEllipse(brush, outer - radius, size - outer - radius, 2 * radius, 2 * radius);
            }
        }
        if (waiting > 0)
            Count(graphics, size, waiting.ToString());
        return bitmap;
    }

    /// <summary>拡張の件数と同じ赤い地に、白い数字を右下に重ねる。</summary>
    static void Count(Graphics graphics, int size, string text)
    {
        using var font = new Font("Segoe UI", size * 0.62f, FontStyle.Bold, GraphicsUnit.Pixel);
        using var format = new StringFormat(StringFormat.GenericTypographic) { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center };
        var height = MathF.Round(size * 0.66f);
        var width = Math.Clamp(MathF.Ceiling(graphics.MeasureString(text, font, size * 4, format).Width) + 2, height, size);
        var area = new RectangleF(size - width, size - height, width, height);
        using var brush = new SolidBrush(Color.FromArgb(0xc5, 0x22, 0x1f));
        using var shape = new GraphicsPath();
        shape.AddRoundedRectangle(area, new SizeF(size / 5f, size / 5f));
        graphics.FillPath(brush, shape);
        graphics.TextRenderingHint = TextRenderingHint.AntiAliasGridFit;
        graphics.DrawString(text, font, Brushes.White, area, format);
    }

    /// <summary>描く大きさ以上で、いちばん小さい絵。</summary>
    static Bitmap Picture(int size)
    {
        var width = new[] { 16, 32, 48, 128 }.First(each => each >= Math.Min(size, 128));
        return new Bitmap(typeof(TrayIcon).Assembly.GetManifestResourceStream($"icon{width}.png")!);
    }
}
