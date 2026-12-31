using System.Diagnostics;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace ComputerUse;

/// <summary>
/// 裏の画面（子セッション）を、窓口から使う側。開くのは、本人がトレイで選んだときだけ。
/// 表示の窓（View.cs）は別のプロセスで、この操作プログラムやランタイムが終わっても残る。次の窓口は、そこにつなぎ直すので、サインインし直さずに済む。
/// 中の操作役（Hand.cs）は窓口ごとに起動し直し、いつも窓口と同じ版で動かす。
/// </summary>
sealed class Back : IScreen, IDisposable
{
    /// <summary>Closed は開いていない、Signing は本人のサインインを待っている、Starting は操作役を起動している、Open は使える。Waiting は、操作役を起動できないまま本人が切断したので、接続するまで休んでいる。Failed は、続けて起動できず、やめた。Outdated は、前の版の表示の窓が残っていて話が通じない。Stuck は、押したままのボタンやキーを離せず、入力を止めている。後の 3 つは、本人の対処が要る。</summary>
    [JsonConverter(typeof(StageNames))]
    public enum Stage { Closed, Signing, Starting, Open, Waiting, Failed, Outdated, Stuck }

    sealed class StageNames() : JsonStringEnumConverter<Stage>(JsonNamingPolicy.CamelCase);

    const int Beat = 1000;  // 操作役に、窓口が動いていることを知らせる間隔（ミリ秒）
    const int Answer = 5000;  // 操作役の応答を待つ時間（ミリ秒）。過ぎたら、起動し直す。
    const int Patience = 3 * 60 * 1000;  // 操作役が続けて動かないとき、起動し直す時間（ミリ秒）。サインインの直後は、中の準備が終わるまで待つ。
    const int Steady = 60 * 1000;  // これだけ動き続けたら（ミリ秒）、Patience を数え直す。

    readonly string pipe;  // 表示の窓とのパイプの名前。一時的なタスクの名前にも使う。
    readonly Func<bool> connected;
    readonly Action alive;
    readonly AutoResetEvent wanted = new(false), resumed = new(false);
    readonly CancellationTokenSource ended = new();
    volatile Link? hand;
    Stream? view;
    int count;
    string why = "";  // 最後に操作役を起動できなかった理由

    /// <summary>どのスレッドからも起きる。</summary>
    public event Action? Changed;

    /// <summary>本人が開くことを選んだのに、表示の窓とつながらなかった。どのスレッドからも起きる。</summary>
    public event Action? Vanished;

    public Stage State { get; private set; }

    /// <summary>address は、このランタイムに決まった場所。別のランタイムの表示の窓と取り違えない。connected は、本人が接続しているか。alive は、トレイが動いていれば戻り、固まっていれば戻らない。</summary>
    public Back(string address, Func<bool> connected, Action alive)
    {
        (this.connected, this.alive) = (connected, alive);
        pipe = $"sagisawa-computer_use-{Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(address.ToLowerInvariant())))[..16]}";
        new Thread(Run) { IsBackground = true }.Start();
    }

    /// <summary>本人が、開くことを選んだ。表示の窓を起動できなければ IOException。</summary>
    public void Open()
    {
        if (State != Stage.Closed)
            return;
        Launch.Start(pipe, Session.Own, "back", pipe);
        wanted.Set();
    }

    /// <summary>本人が接続した。操作役の起動をやめていれば、もう一度始める。</summary>
    public void Resume() => resumed.Set();

    /// <summary>使えないので断る。detail は、起動をやめた理由。</summary>
    public Refused Unready() => new("back", new { back = State, detail = State == Stage.Failed ? why : null });

    /// <summary>表示の窓への、本人の指示（View.cs の See か End）。</summary>
    public void Tell(string order)
    {
        try
        {
            _ = view?.WriteAsync(Encoding.UTF8.GetBytes(order + "\n")).AsTask();  // 相手が固まっていても、トレイを待たせない。
        }
        catch (Exception error) when (Pipes.Cut(error)) { }  // 終わったところ。
    }

    void Run()
    {
        for (var wait = 500; !ended.IsCancellationRequested; wait = 20000)  // 初めは、前から残っているものを探すだけ。
        {
            if (Pipes.Connect(pipe, wait) is { } stream)
            {
                using (view = stream)
                    Watch(stream);
                wanted.Reset();  // つながるまでに重ねて選ばれた分。残すと、終えた後に、もう一度開くのを待ってしまう。
            }
            else if (wait > 500 && !ended.IsCancellationRequested)
                Vanished?.Invoke();
            Turn(Stage.Closed);
            WaitHandle.WaitAny([wanted, ended.Token.WaitHandle]);
        }
    }

    /// <summary>表示の窓が知らせる状態を、終わるまで受け取る。</summary>
    void Watch(Stream stream)
    {
        using var closed = CancellationTokenSource.CreateLinkedTokenSource(ended.Token);
        Thread? keeper = null;
        try
        {
            using var reader = new StreamReader(stream);
            while (reader.ReadLine() is { } line)
                if (View.Said.Read(line) is not { } said)
                    Turn(Stage.Outdated);
                else if (said.Session is not { } session)
                    Turn(Stage.Signing);
                else if (keeper is null)
                {
                    keeper = new Thread(() => Keep(session, closed.Token)) { IsBackground = true };
                    keeper.Start();
                }
        }
        catch (Exception error) when (Pipes.Cut(error)) { }
        closed.Cancel();
        hand?.Dispose();
        keeper?.Join();
    }

    /// <summary>操作役を動かし続ける。続けて動かないか、動かないまま本人が切断したら、やめて、次の接続を待つ。</summary>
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
                // 起動する間に裏の画面が終わり、番号が別のセッションに使われていないか。操作役は、最初の電文を受けるまで何も送らない。
                if (!Pipes.Known(server, session, out process) || session != Session.Child)
                    throw new IOException();
                link = new Link(server);
                link.Ask("beat", new { }, Answer);
                hand = link;
                if (closed.IsCancellationRequested)
                    return;
                opened = Environment.TickCount64;
                why = Texts.BackShort;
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
                    why = error is OperationCanceledException ? Texts.BackSilent : error is Refused ? Texts.BackShort : error.Message;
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
            // 動いていた操作役が終わったときは、切断していても一度は起動する。押したままのボタンやキーは、次の操作役が離す。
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
        if (!ended.IsCancellationRequested)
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

    /// <summary>中でアプリを起動する。許可は Desk.cs が確かめている。</summary>
    public void Start(string path) => (hand ?? throw Unready()).Ask("start", new { path }, Answer);

    /// <summary>配信の裏の取得役（Feeder.cs）を起動する。操作役が動いていなければ偽。</summary>
    public bool Feed(string pipe)
    {
        if (hand is not { } link)
            return false;
        link.Tell("feed", new { pipe });
        return true;
    }

    public Doer Worker() => new Far(this, Interlocked.Increment(ref count));

    /// <summary>操作役の中の作業プロセス。</summary>
    sealed class Far(Back back, int worker) : Doer
    {
        /// <summary>ほかの会話の操作が終わるのを待つ分（Hand.cs）と、操作役が固まったときに、切って窓を調べ直す分を足す。</summary>
        public override int Within(JsonElement given) => Limit(given) + Answer;

        static int Limit(JsonElement given) => Usual(given) + Hand.Turn + 1000;

        public override JsonElement Ask(string operation, Target target, JsonElement given, string? approved)
        {
            if (Closed)
                throw new Refused("stopped");
            if (back.State == Stage.Stuck && (Elements.Acts.Contains(operation) || Elements.Touches.Contains(operation)))
                throw back.Unready();
            return (back.hand ?? throw back.Unready()).Ask("ask", new { worker, operation, target, given, approved }, Limit(given));
        }

        public override void Dispose()
        {
            base.Dispose();
            back.hand?.Tell("drop", new { worker });
        }
    }

    /// <summary>表示の窓とサインインは残す。操作役は、切れたことに気づいて終わる。</summary>
    public void Dispose()
    {
        ended.Cancel();
        hand?.Dispose();
        view?.Dispose();
    }
}
