using System.Collections.Concurrent;
using ComputerUse.Media;

namespace ComputerUse;

/// <summary>
/// 履歴からファイルを作り、管理するホストが少しずつ引き取るまで、メモリに持つ。作るのは、優先度の低い 1 つのスレッドで、合成と視聴を待たせない。
/// 作る間や引き取りを待つ間に履歴が捨てられたら、渡さない。
/// </summary>
sealed class Takes
{
    const int Waiting = 3;  // 作るのを待たせる数
    const int Part = 192 * 1024;  // 1 回に渡す量（バイト）
    const long Most = 64_000_000, Whole = 128_000_000;  // 1 回に作る量と、引き取りを待つ量の合計の上限（バイト）
    const int Late = 500;  // 終わりの分が届くのを待つ時間（ミリ秒）
    const int Idle = 30_000;  // 引き取りが来なければ捨てるまでの時間（ミリ秒）

    /// <summary>できたもの。turn は、作ったときの History.Turn</summary>
    sealed class Ready(string from, History history, int turn, byte[] data)
    {
        public readonly string From = from;
        public readonly byte[] Data = data;
        public long Touched = Environment.TickCount64;
        public bool Stale => history.Turn != turn || Environment.TickCount64 - Touched > Idle;
    }

    sealed record Made(byte[] Data, long Start, long End, int? Width, int? Height);

    readonly BlockingCollection<Action> orders = new(Waiting);
    readonly Dictionary<string, Ready> ready = [];  // ロックを兼ねる。
    readonly Clips clips = new();
    readonly Func<byte[], int, int, (byte[] Data, int Width, int Height)> shrink;

    /// <summary>shrink は、読んだ絵を、上限に収まる JPEG にする。</summary>
    public Takes(Func<byte[], int, int, (byte[], int, int)> shrink)
    {
        this.shrink = shrink;
        new Thread(() =>
        {
            foreach (var order in orders.GetConsumingEnumerable())
                order();
        }) { IsBackground = true, Priority = ThreadPriority.BelowNormal }.Start();
    }

    /// <summary>作るのを頼む。answer には、応答を作る処理を渡す。</summary>
    public void Add(Taking taking, History history, Action<Func<object?>> answer)
    {
        if (!orders.TryAdd(() => answer(() =>
        {
            try
            {
                return Make(taking, history);
            }
            catch (Exception error) when (error is not Refused)
            {
                Log.Say(Texts.Unmade(error.Message));
                throw;
            }
        })))
            throw new Refused("busy");
    }

    object Make(Taking taking, History history)
    {
        var (start, end) = taking.Times is { } times ? (times.Min(), times.Max()) : (taking.Start!.Value, taking.End!.Value);
        Stock Look() => history.Look(taking.History, taking.Hold, start, end) ?? throw new Refused("missing");
        var stock = Look();
        for (var due = Environment.TickCount64 + Late; !(stock.End >= end) && Environment.TickCount64 < due; stock = Look())
            Thread.Sleep(10);
        end = Math.Min(end, stock.End ?? 0);
        if (!(start >= stock.Start) || end <= start && taking.Times is null)  // 静止画は、終わりより少し新しくても、一番近い 1 枚を渡す。
            throw new Refused("range", new { start = stock.Start, end = stock.End });
        var files = taking.Kind switch
        {
            "clip" => [Film(stock, end)],
            "audio" => [new(Clips.Sound(stock, start, end), start, end, null, null)],
            "images" => Pictures(stock, taking.Times!),
            _ => throw new Refused("unknown"),
        };
        byte[] data = files.Count == 1 ? files[0].Data : [.. files.SelectMany(each => each.Data)];
        if (data.Length > Most)
            throw new InvalidOperationException($"{Most / 1_000_000} MB を超える");
        var (take, made) = (Guid.NewGuid().ToString("N"), new Ready(taking.From, history, stock.Turn, data));
        lock (ready)
        {
            Sweep();
            if (ready.Values.Sum(each => (long)each.Data.Length) + data.Length > Whole)
                throw new Refused("busy");
            if (made.Stale)  // 作る間に捨てられた。
                throw new Refused("missing");
            ready[take] = made;
        }
        return new { take, size = data.Length, files = files.Select(each => new { size = each.Data.Length, start = each.Start, end = each.End, width = each.Width, height = each.Height }) };
    }

    static Made Film(Stock stock, long end)
    {
        var (data, start, width, height) = Clips.Film(stock, end, Most);
        return new(data, start, end, width, height);
    }

    List<Made> Pictures(Stock stock, long[] times)
    {
        var nearest = Clips.Nearest(stock, times);
        var made = new Dictionary<long, Made>();
        clips.Pictures(stock, [.. nearest], (time, picture, wide, high) =>
        {
            var (data, width, height) = shrink(picture, wide, high);
            made[time] = new(data, time, time, width, height);
        });
        return [.. nearest.Select(each => made[each])];
    }

    /// <summary>できたものの index 番目</summary>
    public object Give(string from, string take, int index)
    {
        lock (ready)
        {
            var found = Find(from, take);
            if (index < 0 || (long)index * Part >= found.Data.Length)
                throw new Refused("missing");
            found.Touched = Environment.TickCount64;
            return new { data = Convert.ToBase64String(found.Data.AsSpan(index * Part, Math.Min(Part, found.Data.Length - index * Part))) };
        }
    }

    /// <summary>引き取り終えたか、やめた。渡した後に履歴が捨てられていても断るので、引き取った側は、そのときに中身を捨てられる。</summary>
    public object Drop(string from, string take)
    {
        lock (ready)
        {
            Find(from, take);
            ready.Remove(take);
        }
        return new { };
    }

    Ready Find(string from, string take) => ready.TryGetValue(take, out var found) && found.From == from && !found.Stale ? found : throw new Refused("missing");

    /// <summary>渡してはいけなくなったものと、引き取りの来ないものを捨てる。</summary>
    public void Sweep()
    {
        lock (ready)
            foreach (var each in ready.Where(each => each.Value.Stale).Select(each => each.Key).ToList())
                ready.Remove(each);
    }
}
