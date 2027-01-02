using System.Diagnostics;
using System.IO.Pipes;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using Windows.Win32;
using Windows.Win32.Foundation;

namespace ComputerUse;

/// <summary>
/// Child Session（Windows の子セッション）を、窓口から使う側。開くのは、ユーザーが管理の画面で選んだときだけ（Manage.cs）。
/// 表示の窓（View.cs）は別のプロセスで、この操作プログラムやランタイムが終わっても残る。次の窓口は、そこにつなぎ直すので、サインインし直さずに済む。
/// 中の操作役（Hand.cs）は窓口ごとに起動し直し、いつも窓口と同じ版で動かす。
/// </summary>
sealed class ChildSession : IScreen, IDisposable
{
    /// <summary>Closed は開いていない、Signing はユーザーのサインインを待っている、Starting は操作役を起動している、Open は使える。Waiting は、操作役を起動できないままユーザーが停止したので、接続するまで休んでいる。Failed は、続けて起動できず、やめた。Outdated は、前の版の表示の窓が残っていて話が通じない。Stuck は、押したままのボタンやキーを離せず、入力を止めている。後の 3 つは、ユーザーの対処が要る。</summary>
    [JsonConverter(typeof(StageNames))]
    public enum Stage { Closed, Signing, Starting, Open, Waiting, Failed, Outdated, Stuck }

    sealed class StageNames() : JsonStringEnumConverter<Stage>(JsonNamingPolicy.CamelCase);

    const int Beat = 1000;  // 操作役に、窓口が動いていることを知らせる間隔（ミリ秒）
    const int Answer = 5000;  // 操作役の応答を待つ時間（ミリ秒）。過ぎたら、起動し直す。
    public const int Launching = 20000;  // アプリの起動を Windows が受け付けるのを待つ時間（ミリ秒）。ストアアプリでは、動き出すまで戻らない。
    const int Patience = 3 * 60 * 1000;  // 操作役が続けて動かないとき、起動し直す時間（ミリ秒）。サインインの直後は、中の準備が終わるまで待つ。
    const int Steady = 60 * 1000;  // これだけ動き続けたら（ミリ秒）、Patience を数え直す。
    const int Moving = 3000;  // 指示のとおりになるのを待つ時間（ミリ秒）。過ぎても続き、なったときに Changed で伝わる。

    readonly string pipe;  // 表示の窓とのパイプの名前。一時的なタスクの名前にも使う。
    readonly Func<bool> connected;
    readonly Action alive;
    readonly AutoResetEvent wanted = new(false), resumed = new(false);
    readonly CancellationTokenSource closing = new();
    volatile Link? hand;
    Stream? view;
    int count;
    string why = "";  // 最後に操作役を起動できなかった理由
    bool? visible;
    bool asking, quits;  // 表示の窓が、終えてよいかをユーザーに尋ねている。確かめずに終える指示を受けられる。
    string? ended;  // ユーザーが終えたのではなく閉じたときの理由
    readonly Lock ordering = new();

    /// <summary>State・Visible・Detail のどれかが変わった。どのスレッドからも起きる。</summary>
    public event Action? Changed;

    public Stage State { get; private set; }

    /// <summary>表示の窓が見えているか。分からなければ null。</summary>
    public bool? Visible => State != Stage.Closed ? visible : false;

    /// <summary>ユーザーに見せる説明。Failed と、開けなかったか途中で閉じた Closed の理由か、PC の画面で確認を待っていること。</summary>
    public string? Detail => State switch { Stage.Closed => ended, _ when asking => Texts.ChildSessionAsking, Stage.Failed => why, _ => null };

    /// <summary>address は、このランタイムに決まった場所。別のランタイムの表示の窓と取り違えない。connected は、ユーザーが接続しているか。alive は、トレイが動いていれば戻り、固まっていれば戻らない。</summary>
    public ChildSession(string address, Func<bool> connected, Action alive)
    {
        (this.connected, this.alive) = (connected, alive);
        pipe = $"sagisawa-computer_use-{Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(address.ToLowerInvariant())))[..16]}";
        new Thread(Run) { IsBackground = true }.Start();
    }

    /// <summary>ユーザーの指示。サインインは待たない。from は、終えてよい今の状態。サインインを待つ間に終えると、つなぐのをやめるだけで、前から中にあるアプリは残る。</summary>
    public void Order(string order, Stage[] from)
    {
        using var one = ordering.EnterScope();  // 出すのと隠すのは、切り替える指示しかない。重ねて送ると、元に戻る。
        if (order == "open")
            Open();
        else if (order is not ("show" or "hide" or "quit"))
            throw new Refused("unknown");
        else if (State == Stage.Closed)
            throw new Refused("state");
        else if (order == "quit")
        {
            var now = State;
            if (!from.Contains(now))
                throw new Refused("state");
            var cancel = quits && now == Stage.Signing;
            Tell(cancel ? View.Cancel : quits ? View.Quit : View.End);  // 前の版の窓は、サインインの後なら、PC の画面で確かめてから終える。
            SpinWait.SpinUntil(() => State == Stage.Closed || asking || cancel && State != now, Moving);
            if (cancel && State is not (Stage.Signing or Stage.Closed))  // 先にサインインが済んでいたので、やめていない。
                throw new Refused("state");
        }
        else if (Visible != (order == "show"))
        {
            Tell(View.See);
            SpinWait.SpinUntil(() => State == Stage.Closed || Visible == (order == "show"), Moving);
        }
    }

    void Open()
    {
        if (State != Stage.Closed)
            return;
        if (!PInvoke.WTSIsChildSessionsEnabled(out var enabled) || !enabled)
            throw new Refused("child_session_disabled");
        ended = null;
        try
        {
            Launch.Start(pipe, Session.Own, "child-session", pipe);
        }
        catch (IOException error)
        {
            throw new Refused("failed", new { detail = Texts.ChildSessionUnopened(error.Message) });
        }
        wanted.Set();
        SpinWait.SpinUntil(() => State != Stage.Closed, Moving);
    }

    /// <summary>ユーザーが接続した。操作役の起動をやめていれば、もう一度始める。</summary>
    public void Resume() => resumed.Set();

    /// <summary>使えないので断る。detail は、起動をやめた理由。</summary>
    public Refused Unready() => new("child_session", new { child_session = State, detail = State == Stage.Failed ? why : null });

    /// <summary>表示の窓に伝える（View.cs の Hear）。</summary>
    void Tell(string order)
    {
        try
        {
            _ = view?.WriteAsync(Encoding.UTF8.GetBytes(order + "\n")).AsTask();  // 相手が固まっていても、待たない。
        }
        catch (Exception error) when (Pipes.Cut(error)) { }  // 終わったところ。
    }

    void Run()
    {
        for (var wait = 500; !closing.IsCancellationRequested; wait = 20000)  // 初めは、前から残っているものを探すだけ。
        {
            if (Pipes.Connect(pipe, wait) is { } stream)
            {
                ended = null;
                using (view = stream)
                    Watch(stream);
                if (State == Stage.Signing && Session.Child is not null)  // 表示が切れた後の、つなぎ直しだった。
                    ended += Texts.ChildSessionLeft;
                wanted.Reset();  // つながるまでに重ねて選ばれた分。残すと、終えた後に、もう一度開くのを待ってしまう。
            }
            else if (wait > 500 && !closing.IsCancellationRequested)
            {
                ended = Texts.ChildSessionVanished;
                Notify();
            }
            Turn(Stage.Closed);
            WaitHandle.WaitAny([wanted, closing.Token.WaitHandle]);
        }
    }

    /// <summary>表示の窓が知らせる状態を、終わるまで受け取る。</summary>
    void Watch(NamedPipeClientStream stream)
    {
        PInvoke.GetNamedPipeServerProcessId(stream.SafePipeHandle, out var process);
        using var closed = CancellationTokenSource.CreateLinkedTokenSource(closing.Token);
        Thread? keeper = null;
        try
        {
            using var reader = new StreamReader(stream);
            while (reader.ReadLine() is { } line)
            {
                var said = View.Said.Read(line);
                (ended, quits) = (said?.Ended, said?.Quits ?? false);
                var seen = Find(process);
                if (seen != (visible, asking))
                {
                    (visible, asking) = seen;
                    Notify();
                }
                if (said is null)
                    Turn(Stage.Outdated);
                else if (said.Session is not { } session)
                    Turn(Stage.Signing);
                else if (keeper is null)
                {
                    keeper = new Thread(() => Keep(session, closed.Token)) { IsBackground = true };
                    keeper.Start();
                }
            }
        }
        catch (Exception error) when (Pipes.Cut(error)) { }
        closed.Cancel();
        hand?.Dispose();
        keeper?.Join();
    }

    /// <summary>表示の窓が見えているかと、終えてよいかを尋ねているか。前の版の窓でも分かるように、Windows に尋ねる。process は、表示の窓のプロセス。</summary>
    static unsafe (bool? Visible, bool Asking) Find(uint process)
    {
        (bool? Visible, bool Asking) found = (null, false);
        PInvoke.EnumWindows((window, _) =>
        {
            uint owner;
            PInvoke.GetWindowThreadProcessId(window, &owner);
            if (owner != process)
                return true;
            Span<char> title = stackalloc char[64];
            if (!title[..PInvoke.InternalGetWindowText(window, title)].StartsWith(Texts.Brand))  // 題名の続きは、版によって違う。
                return true;
            if (Surface.Class(window) == "#32770")  // 確認のダイアログ
                found.Asking = true;
            else
                found.Visible = PInvoke.IsWindowVisible(window);
            return true;
        }, 0);
        return found;
    }

    /// <summary>操作役を動かし続ける。続けて動かないか、動かないままユーザーが停止したら、やめて、次の接続を待つ。</summary>
    void Keep(uint session, CancellationToken closed)
    {
        var since = Environment.TickCount64;
        while (!closed.IsCancellationRequested)
        {
            Turn(Stage.Starting);
            Link? link = null;
            uint process = 0;
            long opened = 0;
            try
            {
                if (session != Session.Child || session == Session.Own)
                    return;
                var name = $"sagisawa-computer_use-{Guid.NewGuid():N}";
                using var server = Pipes.Serve(name);
                Launch.Start(pipe, session, "hand", name, session.ToString());
                using var due = CancellationTokenSource.CreateLinkedTokenSource(closed);
                due.CancelAfter(30000);
                server.WaitForConnectionAsync(due.Token).GetAwaiter().GetResult();
                // 起動する間に Child Session が終わり、番号が別のセッションに使われていないか。操作役は、最初の電文を受けるまで何も送らない。
                if (!Pipes.Known(server, session, out process) || session != Session.Child)
                    throw new IOException();
                link = new Link(server, said => Marked?.Invoke(said.GetProperty("mark").Deserialize<Mark>()!));
                link.Ask("beat", new { }, Answer);
                hand = link;
                if (closed.IsCancellationRequested)
                    return;
                opened = Environment.TickCount64;
                why = Texts.ChildSessionShort;
                Turn(Stage.Open);
                while (!link.Wait(Beat))
                {
                    alive();
                    Turn(link.Ask("beat", new { }, Answer).GetBoolean() ? Stage.Stuck : Stage.Open);
                }
            }
            catch (Exception error) when (error is Refused or IOException or OperationCanceledException or InvalidOperationException)
            {
                if (opened == 0)
                    why = error is OperationCanceledException ? Texts.ChildSessionSilent : error is Refused ? Texts.ChildSessionShort : error.Message;
            }
            finally
            {
                hand = null;
                link?.Dispose();
                if (link is { Hung: true })  // 自分では終われない。途中の作業プロセスも一緒に終わり、次の操作役が、押したままの物を離す。
                    Kill(process);
            }
            var now = Environment.TickCount64;
            if (opened != 0 && now - opened > Steady)
                since = now;
            resumed.Reset();
            // 動いていた操作役が終わったときは、停止していても一度は起動する。押したままのボタンやキーは、次の操作役が離す。
            Stage? rest = now - since > Patience ? Stage.Failed : opened == 0 && !connected() ? Stage.Waiting : null;
            Turn(rest ?? Stage.Starting);
            if (rest is null)
            {
                closed.WaitHandle.WaitOne(2000);
                continue;
            }
            WaitHandle.WaitAny([resumed, closed.WaitHandle]);
            since = Environment.TickCount64;
        }
    }

    static void Kill(uint process)
    {
        try
        {
            using var found = Process.GetProcessById((int)process);
            if (Pipes.Same(process))
                found.Kill();
        }
        catch (Exception error) when (error is ArgumentException or InvalidOperationException or System.ComponentModel.Win32Exception) { }  // もう終わっている。
    }

    void Turn(Stage stage)
    {
        if (State == stage)
            return;
        State = stage;
        Notify();
    }

    void Notify()
    {
        if (!closing.IsCancellationRequested)
            Changed?.Invoke();
    }

    public List<Sight> Look()
    {
        try
        {
            return hand?.Ask("look", new { }, Answer).Deserialize<List<Sight>>() ?? [];
        }
        catch (Refused)
        {
            return [];  // 操作役が終わった。
        }
    }

    /// <summary>中でアプリを起動し、プロセスの番号を返す。許可は Desk.cs が確かめている。</summary>
    public uint Start(Installed app) => (hand ?? throw Unready()).Ask("start", new { store = app.Store ? app.App.Key[Apps.StoreKey("").Length..] : null, file = app.File, arguments = app.Arguments, folder = app.Folder }, Launching).GetUInt32();

    /// <summary>配信で使う Child Session の取得役（Feeder.cs）を起動する。操作役が動いていなければ偽。</summary>
    public bool Feed(string pipe)
    {
        if (hand is not { } link)
            return false;
        link.Tell("feed", new { pipe });
        return true;
    }

    public Doer Worker() => new Far(this, Interlocked.Increment(ref count));

    public event Action<Mark>? Marked;

    /// <summary>操作役の中の作業プロセス。</summary>
    sealed class Far(ChildSession childSession, int worker) : Doer
    {
        /// <summary>ほかの会話の操作が終わるのを待つ分（Hand.cs）と、操作役が固まったときに、切って窓を調べ直す分を足す。</summary>
        public override int Within(string operation, JsonElement given) => Limit(operation, given) + Answer;

        static int Limit(string operation, JsonElement given) => Usual(operation, given) + (Elements.Acts.Contains(operation) || Elements.Touches.Contains(operation) ? Hand.Turn : 0) + 1000;

        public override JsonElement Ask(string operation, Target target, JsonElement given)
        {
            if (Closed)
                throw new Refused("stopped");
            if (childSession.State == Stage.Stuck && (Elements.Acts.Contains(operation) || Elements.Touches.Contains(operation)))
                throw childSession.Unready();
            return (childSession.hand ?? throw childSession.Unready()).Ask("ask", new { worker, operation, target, given }, Limit(operation, given));
        }

        public override void Dispose()
        {
            base.Dispose();
            childSession.hand?.Tell("drop", new { worker });
        }
    }

    /// <summary>表示の窓とサインインは残す。操作役は、切れたことに気づいて終わる。</summary>
    public void Dispose()
    {
        closing.Cancel();
        hand?.Dispose();
        view?.Dispose();
    }
}
