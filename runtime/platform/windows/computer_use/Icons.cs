using System.Drawing.Drawing2D;

namespace ComputerUse;

/// <summary>トレイのアイコン。</summary>
static class Icons
{
    public static Icon Draw(Color color, bool round, string mark = "")
    {
        var size = SystemInformation.SmallIconSize;
        using var bitmap = new Bitmap(size.Width, size.Height);
        using var graphics = Graphics.FromImage(bitmap);
        using var brush = new SolidBrush(color);
        graphics.SmoothingMode = SmoothingMode.AntiAlias;
        var area = new Rectangle(1, 1, size.Width - 3, size.Height - 3);
        if (round)
            graphics.FillEllipse(brush, area);
        else
            graphics.FillRectangle(brush, area);
        using var font = new Font(FontFamily.GenericSansSerif, size.Height * 0.6f, FontStyle.Bold, GraphicsUnit.Pixel);
        using var middle = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center };
        graphics.DrawString(mark, font, Brushes.White, new RectangleF(0, 0, size.Width, size.Height), middle);
        return Icon.FromHandle(bitmap.GetHicon());
    }
}
