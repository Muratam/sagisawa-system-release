using System.Collections.Concurrent;
using ComputerUse.Media;
using Windows.Win32;

namespace ComputerUse;

/// <summary>
/// 窓のアプリの音を取る。取れるのは、このプロセスのいる画面のアプリだけなので、普段の画面と Child Session に 1 つずつ置く。
/// Windows は、プロセスと、その直接の子の音を分けずに渡す。そこで、次のようにする。
/// ・親と子の両方が対象なら、親だけを取る（Covers）。同じ音を 2 回混ぜないため。
/// ・直接の子が音のセッションを開いたら、先にその親の音を止める。同じアプリの部品か、読む許可のあるアプリと分かったら戻す。違うか、分からなければ、セッションが終わるまで取らない。
/// ・エクスプローラーの音は取らない。スタートから起動したアプリは、どれもその子になる。
/// セッションは、音より先に開く。heard に渡した音も、使う側が少しためてから流すので（SoundBuffer）、hush が呼ばれたら、まだ流していない分を捨てる。
/// </summary>
sealed class Ears : IDisposable
{
    const int Every = 100;  // 調べ直す間隔（ミリ秒）。セッションが開いたときは、待たずに調べる。
    static readonly string Explorer = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows), "explorer.exe");

    readonly Action<uint, ReadOnlySpan<float>> heard;
    readonly Action<uint> hush;
    readonly Action changed;
    readonly AutoResetEvent wake = new(false);
    readonly Thread thread;
    volatile Tuple<uint[][], Readable>? wanted;
    volatile Dictionary<uint, uint>[] covers = [];
    volatile bool ended;

    // ここから下は、調べるスレッドだけが使う。
    readonly Dictionary<uint, Loopback> open = [];
    readonly Dictionary<uint, Member> members = [];

    /// <summary>窓か音のセッションを持つプロセス。終わりかけると調べられなくなるので、初めに調べたものを使い続ける。App は、署名の確認に時間がかかることがあるので、待たない。</summary>
    sealed record Member(uint Parent, long? Born, string? Path, Task<App> App);

    /// <summary>heard・hush・changed は、それぞれ別のスレッドから呼ぶ。渡す番号は、音の元のプロセス。</summary>
    public Ears(Action<uint, ReadOnlySpan<float>> heard, Action<uint> hush, Action changed)
    {
        (this.heard, this.hush, this.changed) = (heard, hush, changed);
        thread = new Thread(Run) { IsBackground = true, Priority = ThreadPriority.AboveNormal };
        thread.Start();
    }

    /// <summary>Set の groups と同じ順の、窓のプロセス → 音の元のプロセス。取らないものは入らない。</summary>
    public Dictionary<uint, uint>[] Covers => covers;

    /// <summary>groups は、配信ごとの、窓のプロセスの組。</summary>
    public void Set(uint[][] groups, Readable readable)
    {
        wanted = new(groups, readable);
        wake.Set();
    }

    void Run()
    {
        using var speakers = new Speakers(() => wake.Set());
        for (; !ended; wake.WaitOne(wanted is { Item1.Length: > 0 } ? Every : Timeout.Infinite))
            if (wanted is var (groups, readable))
                Look(speakers, groups, readable);
        foreach (var each in open.Values)
            each.Dispose();
    }

    void Look(Speakers speakers, uint[][] groups, Readable readable)
    {
        var targets = groups.SelectMany(each => each).ToHashSet();
        HashSet<uint> busy = [];  // 音のセッションを持つプロセス
        var known = true;
        if (targets.Count > 0)
            try
            {
                busy = speakers.Look();
            }
            catch (Exception)  // 音の仕組みが止まっている。
            {
                known = false;
            }
        foreach (var gone in members.Keys.Where(each => !busy.Contains(each) && !targets.Contains(each)).ToList())
            members.Remove(gone);  // 番号は使い回される。
        if (busy.Concat(targets).Where(each => !members.ContainsKey(each)).ToList() is { Count: > 0 } unknown)
        {
            var parents = Family.Parents();
            foreach (var each in unknown)
                members[each] = new(parents.GetValueOrDefault(each), Sights.Started(each)?.Born, Apps.Path(each), Identify(each));
        }
        var usable = !known ? [] : targets.Where(each => Clean(each, busy, readable)).ToHashSet();
        var found = groups.Select(each => Cover([.. each.Where(usable.Contains)])).ToArray();
        var needed = found.SelectMany(each => each.Values).ToHashSet();
        foreach (var (process, old) in open.Where(each => !needed.Contains(each.Key) || each.Value.Broken).ToList())
        {
            open.Remove(process);
            hush(process);
            old.Dispose();
            hush(process);  // 閉じる間に届いた分
        }
        foreach (var process in needed.Where(each => !open.ContainsKey(each)))
            try
            {
                open[process] = new Loopback(process, samples => heard(process, samples));
            }
            catch (Exception) { }  // 次に試し直す。
        if (found.Length == covers.Length && found.Zip(covers).All(pair => pair.First.Count == pair.Second.Count && !pair.First.Except(pair.Second).Any()))
            return;
        covers = found;
        changed();
    }

    /// <summary>process の音を取っても、許可のない別のアプリの音が混ざらないか。</summary>
    bool Clean(uint process, HashSet<uint> busy, Readable readable)
    {
        var parent = members[process];
        return parent.Path is not null && !string.Equals(parent.Path, Explorer, StringComparison.OrdinalIgnoreCase) && busy.Where(each => Follows(each, process)).All(each => Fits(members[each], parent, readable));
    }

    /// <summary>child が、process の直接の子か。親の番号は使い回されるので、親より後に始まったことも見る。</summary>
    bool Follows(uint child, uint process) => child != process && members[child].Parent == process && !(members[child].Born < members[process].Born);

    /// <summary>child の音が、parent の音に入ってよいか。</summary>
    static bool Fits(Member child, Member parent, Readable readable)
    {
        if (string.Equals(child.Path, parent.Path, StringComparison.OrdinalIgnoreCase))
            return true;
        return child is { Path: { } path, App: { IsCompletedSuccessfully: true, Result: var app } } && !readable.Denies(app)
            && (readable.Allows(app) || parent.App.IsCompletedSuccessfully && Apps.Helps(app, path, parent.App.Result, parent.Path!));
    }

    Task<App> Identify(uint process)
    {
        var found = Task.Run(() => Apps.Of(process));
        found.ContinueWith(_ => wake.Set());
        return found;
    }

    /// <summary>
    /// 窓のプロセス → 音の元。直接の親も取るなら、親の分に入る。孫の分は入らないので、祖先の側から決める（親・子・孫の 3 つとも対象なら、親と孫を取る）。
    /// </summary>
    Dictionary<uint, uint> Cover(HashSet<uint> targets)
    {
        bool Kept(uint process) => targets.Contains(process) && !(Follows(process, members[process].Parent) && Kept(members[process].Parent));
        bool Follows(uint child, uint parent) => targets.Contains(parent) && this.Follows(child, parent);
        return targets.ToDictionary(each => each, each => Kept(each) ? each : members[each].Parent);
    }

    public void Dispose()
    {
        ended = true;
        wake.Set();
        thread.Join();
    }
}
