using Windows.Win32.Graphics.Direct3D11;
using Windows.Win32.Graphics.Dxgi.Common;

namespace ComputerUse.Media;

/// <summary>履歴から、ファイルの中身を作る。1 つのスレッドだけで使う。時刻はミリ秒</summary>
public sealed unsafe class Clips : IDisposable
{
    Gpu? gpu;  // 静止画に使う。合成とは別に持ち、作り直しも別にする。作るたびにハンドルが少し残るので、使い続ける。

    static IEnumerable<Piece> Sounds(Stock stock) => stock.Groups.SelectMany(each => each.Sounds).DistinctBy(each => each.Time);

    /// <summary>音声付きの MP4 と、その始まり。頼んだ所の前のキーフレームから始める。limit バイトを超えるなら例外</summary>
    public static (byte[] Data, long Start, int Width, int Height) Film(Stock stock, long end, long limit)
    {
        var (first, last) = (stock.Groups[0], History.Time(end));
        var sounds = Sounds(stock).Where(each => each.Time > first.Began - History.Time(Tone.Step) && each.Time < last).ToList();  // 始まりをまたぐ 1 つから
        return (Mp4.Write([.. stock.Groups.TakeWhile(each => each.Began < last)], sounds, last, limit), History.Stamp(sounds[0].Time), first.Width, first.Height);
    }

    /// <summary>WAV</summary>
    public static byte[] Sound(Stock stock, long start, long end) => Tone.Wav(Sounds(stock), History.Time(start), History.Time(end));

    /// <summary>times のそれぞれに一番近い 1 枚の時刻</summary>
    public static long[] Nearest(Stock stock, long[] times)
    {
        var all = stock.Groups.SelectMany(each => each.Pictures).Select(each => each.Time).ToList();
        return [.. times.Select(each => all.MinBy(time => Math.Abs(time - History.Time(each)))).Select(History.Stamp)];
    }

    /// <summary>Nearest が返した時刻の絵。shown には、時刻と、Canvas.Read と同じ形の絵を、古い順に渡す。</summary>
    public void Pictures(Stock stock, HashSet<long> times, Action<long, byte[], int, int> shown)
    {
        if (gpu is null or { Lost: true })
        {
            gpu?.Dispose();
            gpu = new();
        }
        using var develop = new Develop(gpu);
        var (width, height) = (stock.Groups[0].Width, stock.Groups[0].Height);
        using var picture = gpu.Texture(width, height, DXGI_FORMAT.DXGI_FORMAT_B8G8R8A8_UNORM, D3D11_BIND_FLAG.D3D11_BIND_RENDER_TARGET | D3D11_BIND_FLAG.D3D11_BIND_SHADER_RESOURCE);
        var given = new Queue<long>();  // デコーダーに渡した順
        using var decoder = new Decoder(gpu, (texture, slice, area) =>
        {
            var time = given.Dequeue();
            if (!times.Contains(time))
                return;
            develop.Draw(texture, slice, area, picture);
            shown(time, gpu.Read(picture, width, height), width, height);
        });
        foreach (var group in stock.Groups)
        {
            var last = group.Pictures.FindLastIndex(each => times.Contains(History.Stamp(each.Time)));
            foreach (var (time, data) in group.Pictures.Take(last + 1))
            {
                given.Enqueue(History.Stamp(time));
                decoder.Put(data);
            }
        }
        decoder.Finish();
    }

    public void Dispose() => gpu?.Dispose();
}
