using System.Diagnostics;

namespace ComputerUse.Media;

/// <summary>圧縮済みの、映像 1 枚か、音 20 ミリ秒。</summary>
readonly record struct Piece(long Time, byte[] Data);

/// <summary>キーフレームから、次のキーフレームの前まで。これだけで再生できる。Sounds は、戻し始めの乱れを捨てられるように、少し前（Lead）から持つ。</summary>
sealed class Group(long began, int width, int height, IEnumerable<Piece> lead)
{
    public const long Lead = 100;  // ミリ秒

    public readonly long Began = began;
    public readonly int Width = width, Height = height;
    public readonly List<Piece> Pictures = [], Sounds = [.. lead];
    public long Size;
}

/// <summary>確保した区間。中身は履歴と同じ物を指す。Start と End はミリ秒</summary>
sealed class Hold(History of, string id, long start, long end, List<Group> groups)
{
    public readonly History Of = of;
    public readonly string Id = id;
    public readonly long Start = start, End = end;
    public readonly List<Group> Groups = groups;
}

/// <summary>この合成役の、すべての配信の履歴と区間の量を見る。Gate は、History の中身も守る。</summary>
sealed class Shelf
{
    public readonly Lock Gate = new();
    public readonly List<Hold> Holds = [];  // 古い順
    public long Size;  // 履歴の中身（バイト）。区間だけに残っている分は含まない。
}

/// <summary>履歴から取り出した分。Start と End は、取り出せる範囲（ミリ秒）で、まだ何もなければ null。Groups は、頼んだ所を含む分だけ。Turn は、そのときの History.Turn</summary>
public sealed class Stock
{
    internal readonly List<Group> Groups;
    public long? Start { get; }
    public long? End { get; }
    public int Turn { get; }

    internal Stock(int turn, long? start, long? end, List<Group> groups) => (Turn, Start, End, Groups) = (turn, start, end, groups);
}

/// <summary>
/// 1 つの配信の履歴。エンコード済みの映像と音を、メモリに持つ。どのスレッドからも使える。
/// 1 つの Id の間は、会話に見せてよい物だけが届く。見せてよくなくなると、管理するホストが Id を替えるか外し、ここで区間も含めて全部捨てる。一部だけを隠すことはしない。
/// 電文の時刻は、Stopwatch をミリ秒にしたもの。
/// </summary>
public sealed class History
{
    const int Every = 2000;  // キーフレームの間隔（ミリ秒）。MP4 はキーフレームから始まるので、指定より早く始まる幅の上限になる。短くすると、静かな画面の通信量が増える。
    const int Spare = 5;  // 頼まれた長さより余分に持つ秒数。一番古い所の取り出しが、電文の往復の間に範囲の外にならないようにする。
    const long Mega = 1_000_000, Most = 512 * Mega, Held = 256 * Mega;  // 1 秒の上限と、すべての配信の履歴、すべての区間の上限（バイト）
    const int Settle = 1000;  // 捨ててから録り始めるまでの時間（ミリ秒）。タブの絵と音は遅れて届くので、見せてよくない物が残っている間は録らない。
    const long Ahead = 1000;  // 区間の終わりが、届いた分より新しくてよい幅（ミリ秒）。続きは、届くたびに加える。
    const int Late = 50;  // 同時に鳴って光ったものの、音が絵より遅れて届く時間（ミリ秒）。取得したアプリの音を、ためてから混ぜるため（SoundBuffer.cs）。
    static readonly long Milli = Stopwatch.Frequency / 1000;

    readonly Shelf shelf;
    readonly List<Group> groups = [];
    volatile string? id;
    volatile int turn;
    Keep? wanted;
    readonly Dictionary<string, Hold?> holds = [];  // 番号 → 確保した区間。できなかったか、容量のために捨てたものは null
    long from;  // これより前の時刻の物は、遅れて届いても入れない。
    long pictured, sounded;  // 届いた所
    (int Width, int Height) size;

    internal History(Shelf shelf) => this.shelf = shelf;

    /// <summary>録っている履歴の番号。録っていなければ null</summary>
    public string? Id => id;

    /// <summary>全部を捨てるたびに増える。取り出した物を渡してよいかを、これで確かめる。</summary>
    public int Turn => turn;

    internal static long Time(long milliseconds) => milliseconds * Milli;
    internal static long Stamp(long time) => time / Milli;

    /// <summary>今の時刻（ミリ秒）</summary>
    public static long Now => Stamp(Stopwatch.GetTimestamp());

    /// <summary>今の様子。</summary>
    public Kept Kept
    {
        get
        {
            lock (shelf.Gate)
                return new(id, [.. (wanted?.Holds ?? []).Select(each => new KeptHold(each.Id, holds[each.Id] is null ? "gone" : "held", each.Start, each.End))]);
        }
    }

    /// <summary>want が届くたびに呼ぶ。戻ったときには、要らなくなった物は捨て終えている。</summary>
    public void Set(Keep? given)
    {
        lock (shelf.Gate)
        {
            if (given?.Id != id)
            {
                Forget();
                holds.Clear();
                id = given?.Id;
            }
            wanted = given;
            foreach (var gone in holds.Keys.Except((given?.Holds ?? []).Select(each => each.Id)).ToList())
                Release(gone);
            foreach (var each in given?.Holds ?? [])
                if (!holds.ContainsKey(each.Id))
                    Hold(each);
            Trim();
        }
    }

    /// <summary>区間も含めて全部捨て、始めから録る。</summary>
    public void Forget()
    {
        lock (shelf.Gate)
        {
            Clear();
            shelf.Holds.RemoveAll(each => each.Of == this);
            foreach (var each in holds.Keys.ToList())
                holds[each] = null;
            from = Stopwatch.GetTimestamp() + Time(Settle);
            turn++;
        }
    }

    void Hold(WantHold want)
    {
        holds[want.Id] = null;
        if (Reach() is not var (start, end) || want.Start < start || want.End > end + Ahead || want.End <= want.Start)
            return;
        var made = new Hold(this, want.Id, want.Start, want.End, Part(groups, want.Start, want.End));
        holds[want.Id] = made;
        shelf.Holds.Add(made);
        while (shelf.Holds.SelectMany(each => each.Groups).Distinct().Sum(each => each.Size) > Held)
        {
            var old = shelf.Holds[0];
            shelf.Holds.RemoveAt(0);
            old.Of.holds[old.Id] = null;
        }
    }

    void Release(string hold)
    {
        if (holds.Remove(hold, out var found) && found is not null)
            shelf.Holds.Remove(found);
    }

    void Clear()
    {
        shelf.Size -= groups.Sum(each => each.Size);
        groups.Clear();
    }

    /// <summary>time の 1 枚を、キーフレームにするか。since は、前に作らせてからの時間（ミリ秒）</summary>
    internal bool Due(long time, long since)
    {
        lock (shelf.Gate)
            return id is not null && time >= from && (groups.Count == 0 || since >= Every);
    }

    /// <summary>エンコーダーを作り直した。前の分とはつなげられないので、始めから録る。区間は残す。</summary>
    internal void Begin(int width, int height)
    {
        lock (shelf.Gate)
        {
            Clear();
            size = (width, height);
        }
    }

    internal void Picture(ReadOnlySpan<byte> data, long time, bool key)
    {
        if (id is null)
            return;
        var piece = new Piece(time, data.ToArray());
        lock (shelf.Gate)
        {
            if (id is null || time < from || groups.Count == 0 && !key)
                return;
            if (key)
                Open(time);
            groups[^1].Pictures.Add(piece);
            Grow(groups[^1], piece);
            pictured = time;
            Trim();
        }
    }

    void Open(long time)
    {
        var last = groups.LastOrDefault();
        var made = new Group(time, size.Width, size.Height, last?.Sounds.Where(each => each.Time >= time - Time(Group.Lead)) ?? []);
        foreach (var hold in holds.Values)
            if (hold is not null && hold.End > Stamp(time) && hold.Groups[^1] == last)
                hold.Groups.Add(made);
        groups.Add(made);
        if (last is null)
            sounded = time;
    }

    internal void Sound(ReadOnlySpan<byte> packet, long time)
    {
        if (id is null)
            return;
        time -= Time(Late);
        var piece = new Piece(time, packet.ToArray());
        lock (shelf.Gate)
        {
            if (id is null || time < from || groups.Count == 0)
                return;
            // 映像より遅れて届くので、1 つ前のまとまりの分もある。
            for (var each = Math.Max(0, groups.Count - 2); each < groups.Count; each++)
                if (time >= groups[each].Began - Time(Group.Lead) && (each + 1 == groups.Count || time < groups[each + 1].Began))
                {
                    groups[each].Sounds.Add(piece);
                    Grow(groups[each], piece);
                }
            sounded = time + Time(Tone.Step);
        }
    }

    void Grow(Group group, Piece piece)
    {
        group.Size += piece.Data.Length;
        shelf.Size += piece.Data.Length;
    }

    /// <summary>古い方から捨てる。</summary>
    void Trim()
    {
        var limit = wanted is null ? 0 : wanted.Seconds + Spare;
        while (groups.Count > 1 && (groups[1].Began <= pictured - Time(limit * 1000L) || groups.Sum(each => each.Size) > limit * Mega || shelf.Size > Most))
        {
            shelf.Size -= groups[0].Size;
            groups.RemoveAt(0);
        }
    }

    /// <summary>映像と音の両方が届いている範囲</summary>
    (long Start, long End)? Reach() => groups.Count == 0 || Math.Min(pictured, sounded) <= groups[0].Began ? null : (Stamp(groups[0].Began), Stamp(Math.Min(pictured, sounded)));

    /// <summary>start の前のキーフレームから、end まで</summary>
    static List<Group> Part(List<Group> all, long start, long end)
    {
        var first = Math.Max(0, all.FindLastIndex(each => Stamp(each.Began) <= start));
        return [.. all.Skip(first).TakeWhile((each, index) => index == 0 || Stamp(each.Began) < end)];
    }

    /// <summary>番号が今のものでないか、区間がなければ null。</summary>
    public Stock? Look(string asked, string? hold, long start, long end)
    {
        lock (shelf.Gate)
        {
            if (asked != id || hold is not null && holds.GetValueOrDefault(hold) is null)
                return null;
            var all = hold is null ? groups : holds[hold]!.Groups;
            // 最後の 2 つには、まだ届く。
            List<Group> copied = [.. Part(all, start, end).Select(each => new Group(each.Began, each.Width, each.Height, each.Sounds) { Size = each.Size })];
            foreach (var (made, each) in copied.Zip(Part(all, start, end)))
                made.Pictures.AddRange(each.Pictures);
            if (hold is null)
                return Reach() is var (begin, last) ? new(turn, begin, last, copied) : new(turn, null, null, copied);
            // 最後のまとまりが履歴でも最後なら、絵も音もまだ届く。1 つ前になったら、遅れて届く音だけ。履歴から外れたら、もう届かない。
            var reached = all[^1] == groups.LastOrDefault() ? Math.Min(pictured, sounded) : groups.Contains(all[^1]) ? sounded : long.MaxValue;
            return new(turn, holds[hold]!.Start, Math.Min(holds[hold]!.End, Stamp(reached)), copied);
        }
    }
}
