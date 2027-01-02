using System.Collections.Concurrent;
using System.ComponentModel;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text.Json;
using Windows.Win32.UI.Input.KeyboardAndMouse;
using Windows.Win32.UI.Shell;

namespace ComputerUse;

/// <summary>
/// Child Session の中の操作役。窓口（ChildSession.cs）に頼まれて、窓を調べ、アプリを起動し、作業プロセス（Work.cs）と、配信で使う Child Session の取得役（Feeder.cs）を動かす。許可と担当は、窓口が確かめている。
/// 窓口との接続が切れるか、窓口が固まったら、押したままのボタンとキーを離して終わる。起動したアプリは残る。
/// </summary>
static class Hand
{
    public const int Turn = 5000;  // ほかの会話の操作が終わるのを待つ時間（ミリ秒）
    const int Stuck = 5 * 60 * 1000;  // これだけ離せなければ（ミリ秒）、窓口がユーザーに、終えて開き直すよう伝える。

    const int Silence = 5;  // 窓口の合図（ChildSession.cs の Beat）がこの秒数届かなければ、固まったとみなす。

    static readonly SemaphoreSlim turn = new(1);  // カーソルとフォーカスは、会話が複数あっても 1 つしかない。変える操作は 1 つずつ通し、判定してから送り終えるまで、ほかの会話の操作を挟ませない。
    static readonly ConcurrentDictionary<int, Worker> workers = [];
    static long since;  // 離せるのを待ち始めた時刻。待っていなければ 0

    /// <summary>pipe は窓口が待つパイプの名前、session は Child Session の番号。</summary>
    public static void Run(string pipe, uint session)
    {
        Input.Allow(session);
        turn.Wait();
        if (Pipes.Connect(pipe, 10000) is not { } stream)
            return;
        var outgoing = new BlockingCollection<byte[]>();  // 書くのは専用のスレッド。窓口が読むのを待って、作業を遅らせない。
        new Thread(() =>
        {
            try
            {
                foreach (var each in outgoing.GetConsumingEnumerable())
                    stream.Write([.. each, (byte)'\n']);
            }
            catch (Exception error) when (Pipes.Cut(error)) { }  // 読む側が気づく。
        }) { IsBackground = true }.Start();
        var begun = false;
        var sights = new Sights();
        object? Answer(string operation, JsonElement given, Worker? worker) => operation switch
        {
            "beat" => Interlocked.Read(ref since) is var began && began != 0 && Environment.TickCount64 - began > Stuck,
            "look" => sights.Look(),
            "start" => given.GetProperty("store").GetString() is { } store ? Activate(store) : Start(given.GetProperty("file").GetString()!, given.GetProperty("arguments").GetString()!, given.GetProperty("folder").GetString()!),
            "feed" => Feed(given.GetProperty("pipe").GetString()!),
            "ask" => Ask(worker ?? throw new Refused("stopped"), given),
            _ => throw new Refused("unknown"),
        };
        var dropped = new HashSet<int>();  // 止められた作業役。番号は使い回されない。
        // 窓口が固まると、ユーザーは停止を選べない。時刻ではなく回数で数え、PC のスリープを挟んでも固まったとみなさない。
        var silent = 0;
        new Thread(() =>
        {
            for (; Interlocked.Increment(ref silent) <= Silence; Thread.Sleep(1000)) ;
            stream.Dispose();
        }) { IsBackground = true }.Start();
        try
        {
            using var reader = new StreamReader(stream);
            while (reader.ReadLine() is { } line)
            {
                Volatile.Write(ref silent, 0);
                if (!begun)  // 窓口が、ここが Child Session だと照合し終えた。前の操作役が途中で終わっていれば、ここで離す。
                {
                    begun = true;
                    Free(false);
                }
                var request = JsonDocument.Parse(line).RootElement;
                var (operation, given) = (request.GetProperty("operation").GetString()!, request.GetProperty("arguments"));
                // 止めた後で、前に頼まれた操作が始まらないように、届いた順にここで決める。
                var worker = given.TryGetProperty("worker", out var found) ? found.GetInt32() : 0;
                if (operation == "drop")
                {
                    dropped.Add(worker);  // 行き違いで後から届いた操作を、新しい作業役で始めない。
                    Drop(worker);
                    continue;
                }
                var doer = worker == 0 || dropped.Contains(worker) ? null : workers.GetOrAdd(worker, _ => new($"work {session}", mark => outgoing.Add(JsonSerializer.SerializeToUtf8Bytes(new { mark }))));
                Task.Run(() => outgoing.Add(Reply.Of(request.GetProperty("id").GetInt32(), () => Answer(operation, given, doer))));
            }
        }
        catch (Exception error) when (Pipes.Cut(error)) { }
        if (!begun)
            return;
        foreach (var each in workers.Keys)
            Drop(each);
        turn.Wait();  // 途中だった実入力は、離してから順番を返す。Child Session が終われば、このプロセスも終わる。
    }

    static object Ask(Worker worker, JsonElement given)
    {
        var operation = given.GetProperty("operation").GetString()!;
        object Work() => worker.Ask(operation, given.GetProperty("target").Deserialize<Target>()!, given.GetProperty("given"));
        if (!Elements.Touches.Contains(operation) && !Elements.Acts.Contains(operation))
            return Work();
        if (!turn.Wait(Turn))
            throw new Refused(Interlocked.Read(ref since) != 0 ? "blocked" : "busy");
        var (sent, done, doubtful) = (true, false, false);
        try
        {
            var answer = Work();
            done = true;
            return answer;
        }
        catch (Refused refused)
        {
            sent = refused.Outcome != Outcome.Stopped;
            doubtful = refused.Message == "blocked";  // 確認画面が出て、離したことが届いていないかもしれない。画面がもう閉じていると、Windows は押していないと答える。
            throw;
        }
        finally
        {
            if (sent && Elements.Touches.Contains(operation))
                Free(doubtful, done ? [] : Input.Pressed(operation, new(given.GetProperty("given"))));  // 作業プロセスが途中で終わらされると、押したままになる。済んだなら離し終えている。右ボタンを離したことだけがまた届くと、メニューが開くアプリがある。
            else
                turn.Release();
        }
    }

    /// <summary>押したままのボタンとキーを離してから、順番を返す。離せない間は、いつまでも次を通さない。pressed は、途中だったかもしれない操作が押した物。doubtful なら、初めから状態によらず離す。</summary>
    static void Free(bool doubtful, params VIRTUAL_KEY[] pressed)
    {
        if (Input.Release(doubtful ? pressed : []))
        {
            turn.Release();
            return;
        }
        Interlocked.Exchange(ref since, Environment.TickCount64);
        Task.Run(() =>
        {
            while (!Input.Release(pressed))
                Thread.Sleep(200);
            Interlocked.Exchange(ref since, 0);
            turn.Release();
        });
    }

    static void Drop(int worker)
    {
        if (workers.TryRemove(worker, out var found))
            found.Dispose();
    }

    /// <summary>配信で使う Child Session の取得役（Feeder.cs）を起動する。合成役とは、自分でつながる。</summary>
    static object? Feed(string pipe)
    {
        using var started = Job.Add(Process.Start(new ProcessStartInfo(Environment.ProcessPath!, ["stream", "child-session", pipe]))!);
        return null;
    }

    /// <summary>ストアアプリを起動する。実行ファイルを直接始めると、Windows に断られる。前から動いていれば、そのプロセスの番号が返ることがある。</summary>
    static object Activate(string id)
    {
        try
        {
            return Shell.Run(() =>
            {
                unsafe
                {
                    uint process;
                    fixed (char* name = id)
                        ((IApplicationActivationManager)new ApplicationActivationManager()).ActivateApplication(name, null, ACTIVATEOPTIONS.AO_NOERRORUI, out process);
                    return process;
                }
            }).GetAwaiter().GetResult();
        }
        catch (Exception error) when (error is COMException or UnauthorizedAccessException or FileNotFoundException or ArgumentException)  // Windows の答えは、番号ごとに違う例外になる。
        {
            throw new Refused("start", new { detail = error.Message });
        }
    }

    static object Start(string file, string arguments, string folder)
    {
        try
        {
            using var started = Process.Start(new ProcessStartInfo(file, arguments) { UseShellExecute = false, WorkingDirectory = Directory.Exists(folder) ? folder : Path.GetDirectoryName(file)! })!;
            return started.Id;
        }
        catch (Win32Exception error)
        {
            const int Elevation = 740;  // ERROR_ELEVATION_REQUIRED
            throw error.NativeErrorCode == Elevation ? new Refused("elevation") : new Refused("start", new { detail = error.Message });
        }
    }
}
