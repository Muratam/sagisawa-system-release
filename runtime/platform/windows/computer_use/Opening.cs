using System.Runtime.InteropServices;
using System.Text.Json;
using Windows.Win32;
using Windows.Win32.System.Diagnostics.ToolHelp;

namespace ComputerUse;

/// <summary>インストール済みのアプリの一覧と、その起動。</summary>
sealed partial class Desk
{
    const int Opening = 15000;  // 起動したアプリの窓が出るのを待つ時間（ミリ秒）
    const int Settled = 3000;  // 前から動いている方に頼みを渡して終わったアプリの、新しい窓を待つ時間（ミリ秒）
    const int Following = 2 * 60 * 1000;  // 起動した後から出た窓も、会話の担当にする時間（ミリ秒）。起動中の画面の後に本体の窓が出るアプリや、起動の遅いアプリのため。

    readonly List<Opened> openings = [];  // 会話が起動し、窓をまだ見張っているアプリ。gate で守る。

    /// <summary>
    /// 会話が起動したアプリ 1 つ。Last は、起動する前に最後に付けた窓の番号。
    /// Programs は、起動したプロセスと、そこから始まったもの。起動役の実行ファイルが、別の本体を始めて終わるアプリがある。
    /// </summary>
    sealed class Opened(string owner, string who, Func<Window, bool> same, int last)
    {
        readonly long since = DateTime.UtcNow.ToFileTimeUtc();
        readonly Dictionary<uint, long> programs = [];  // プロセスの番号 → 始まった時刻

        public string Owner => owner;
        public string Who => who;
        /// <summary>担当にした窓。ユーザーが担当を外した後に、また担当にしない。</summary>
        public HashSet<int> Taken { get; } = [];
        /// <summary>起動の要求が、窓を待っている。その間だけは、同じアプリの新しい窓なら、起動したプロセスのものでなくても受け取る。前から動いている方が、窓を開くアプリがある。</summary>
        public bool Waiting { get; set; } = true;
        public long Until { get; set; } = long.MaxValue;

        /// <summary>起動したプロセス。前から動いていたものなら、ほかの窓も持つので、見張らない。</summary>
        public void Start(uint process)
        {
            if (Sights.Started(process) is not { } found || found.Born >= since)
                programs[process] = since;
        }

        /// <summary>起動したプロセスから始まったものを加える。</summary>
        public unsafe void Follow()
        {
            if (programs.Count == 0)
                return;
            using var all = PInvoke.CreateToolhelp32Snapshot_SafeHandle(CREATE_TOOLHELP_SNAPSHOT_FLAGS.TH32CS_SNAPPROCESS, 0);
            var each = new PROCESSENTRY32W { dwSize = (uint)sizeof(PROCESSENTRY32W) };
            var parents = new List<(uint Process, uint Parent)>();
            for (var more = PInvoke.Process32FirstW(all, ref each); more; more = PInvoke.Process32NextW(all, ref each))
                parents.Add((each.th32ProcessID, each.th32ParentProcessID));
            while (parents.Where(one => !programs.ContainsKey(one.Process) && programs.ContainsKey(one.Parent)).ToList() is { Count: > 0 } children)
            {
                parents.RemoveAll(children.Contains);
                foreach (var (process, parent) in children)
                    if (Sights.Started(process) is { } found && found.Born >= programs[parent])  // 番号は使い回される。
                        programs[process] = found.Born;
            }
        }

        public bool Alive => programs.Keys.Any(each => Sights.Started(each) is { } found && found.Born >= since);

        public bool Made(Window window) => window.Number > last && !Taken.Contains(window.Number)
            && (Waiting && same(window) || (window.Sight.Inside ?? window.Sight.Identity.Program) is var program && programs.TryGetValue(program.Process, out var born) && program.Born >= born);
    }

    /// <summary>起動できるアプリの一覧。Child Session を開いていなくても読める。</summary>
    public object Installed(string owner, string who, string id, JsonElement given)
    {
        var due = Environment.TickCount64 + Whole - 5000;  // 残りは、動いているものとアイコンを調べる分
        var asked = new Given(given);
        var (query, limit, from, pictured) = (asked.Text("query"), asked.Number("limit", 100), int.Parse(asked.Text("cursor") ?? "0"), asked.Flag("icons"));
        List<(string, string)> conditions = [(Texts.Limit, limit.ToString())];
        if (query is not null)
            conditions.Insert(0, (Texts.Query, query));
        if (from > 0)
            conditions.Add((Texts.From, (from + 1).ToString()));
        var all = Catalog.List(due);  // 時間が足りずに断ると、1 回だけの許可が無駄になるので、先に調べる。
        permits.LookUp("installed_apps", new { query, limit, from, icons = pictured }, [.. conditions], owner, who, id);
        var found = all.Where(each => query is null || each.Fits(query)).ToList();
        var (here, there) = (Catalog.Live(Session.Own), Session.Child is { } session ? Catalog.Live(session) : []);
        return new
        {
            apps = found.Skip(from).Take(limit).Select(each =>
            {
                var (mine, child) = (here.Any(each.Is), there.Any(each.Is));
                var barred = each.Barred ?? (mine ? "elsewhere" : null);
                return new
                {
                    app_id = each.Id, name = each.Name, publisher = each.Publisher, version = each.Version, store = each.Store,
                    running = new[] { mine ? "own_screen" : null, child ? "child_session" : null }.OfType<string>(),
                    openable = barred is null, barred, permission = Permission(each.App), icon = pictured ? each.Icon() : null,
                };
            }).ToList(),
            total = found.Count, next = from + limit < found.Count ? $"{from + limit}" : null, child_session = childSession.State,
        };
    }

    /// <summary>Child Session でアプリを起動し、開いた窓を担当にして返す。後から出た窓も、しばらくは出たときに担当にする（Adopt）。</summary>
    public object Open(string owner, string who, string id, string wanted)
    {
        var end = Environment.TickCount64 + Whole;
        var halted = Halted();
        if (childSession.State != ChildSession.Stage.Open)
            throw childSession.Unready();
        var found = Catalog.List(end - ChildSession.Launching).FirstOrDefault(each => each.Id == wanted) ?? throw new Refused("app");
        var app = found.App;
        if (found.Barred == "elevation")  // 起動できないものの許可を、ユーザーに尋ねない。
            throw new Refused("elevation", new { app = app.Name });
        permits.Need(app, Level.Operate, owner, who, id);
        if (Catalog.Live(Session.Own).Any(found.Is))  // 二重の起動を、動いている方の窓に渡すアプリがある。ユーザーの窓が前に出てしまう。
            throw new Refused("elsewhere", new { app = app.Name });
        if (Environment.TickCount64 + ChildSession.Launching > end)
            throw new Refused("late");
        bool Same(Window window) => window.App.Key == app.Key || Apps.Path((window.Sight.Inside ?? window.Sight.Identity.Program).Process) is { } path && found.Is(path);
        var already = Look().Any(each => each.Screen == childSession && Same(each));
        Opened opening;
        lock (gate)
        {
            if (halted.IsCancellationRequested || !connected())  // 調べる間に止められたかもしれないので、起動の直前に確かめる。
                throw new Refused("stopped");
            openings.Add(opening = new(owner, who, Same, count));
        }
        try
        {
            var process = childSession.Start(found);
            lock (gate)
                opening.Start(process);
            var due = Math.Min(Environment.TickCount64 + Opening, end);
            while (true)
            {
                var now = Look();
                bool alive;
                lock (gate)
                {
                    if (halted.IsCancellationRequested)
                        throw new Refused("stopped", outcome: Outcome.Done);
                    alive = opening.Alive;
                    if (now.Where(each => opening.Taken.Contains(each.Number)).ToList() is { Count: > 0 } shown || Environment.TickCount64 >= due)
                    {
                        (opening.Waiting, opening.Until) = (false, Environment.TickCount64 + Following);
                        return new { app_id = found.Id, apps = now.Where(each => opening.Taken.Contains(each.Number)).Select(each => Describe(each, owner)).ToList(), already };
                    }
                }
                if (already && !alive)
                    due = Math.Min(due, Environment.TickCount64 + Settled);
                Thread.Sleep(200);
            }
        }
        catch
        {
            lock (gate)
                openings.Remove(opening);
            throw;
        }
    }

    /// <summary>会話が起動したアプリの新しい窓を、その会話の担当にする。窓を調べ直すたびに、gate を取ってから呼ぶ。許可は、担当とは別に、使うときに確かめる。</summary>
    void Adopt()
    {
        openings.RemoveAll(each => each.Until < Environment.TickCount64 || !connected());
        if (openings.Count == 0)
            return;
        foreach (var opening in openings)
            opening.Follow();
        foreach (var window in windows.Where(each => each.Screen == childSession && !each.App.Closed && Root(each).Number == each.Number && Holder(each) is null).ToList())
            if (openings.FindLast(each => each.Made(window)) is { } opening)
            {
                opening.Taken.Add(window.Number);
                Take(opening.Owner, opening.Who, window.Number);
            }
    }
}
