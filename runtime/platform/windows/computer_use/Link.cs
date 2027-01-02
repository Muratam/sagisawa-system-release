using System.Collections.Concurrent;
using System.IO.Pipes;
using System.Text.Json;
using Windows.Win32;

namespace ComputerUse;

/// <summary>要求への応答の電文。Channel.cs と Hand.cs が使う。</summary>
static class Reply
{
    public static byte[] Of(int id, Func<object?> run, JsonSerializerOptions? names = null)
    {
        try
        {
            return JsonSerializer.SerializeToUtf8Bytes(new { id, result = run() }, names);
        }
        catch (Refused refused)
        {
            return Refuse(id, refused, names);
        }
        catch (Exception error)
        {
            return Refuse(id, new("failed", new { detail = error.Message }, Outcome.Unknown), names);
        }
    }

    public static byte[] Refuse(int id, Refused refused, JsonSerializerOptions? names = null) =>
        JsonSerializer.SerializeToUtf8Bytes(new { id, error = refused.Message, more = refused.More, state = refused.Outcome }, names);

    /// <summary>応答の中身。断られていれば、その理由で断る。</summary>
    public static JsonElement Open(JsonElement answer) => answer.TryGetProperty("error", out var error)
        ? throw new Refused(error.GetString()!, answer.GetProperty("more"), answer.GetProperty("state").Deserialize<Outcome>()) : answer.GetProperty("result");
}

/// <summary>
/// ほかの役への接続。窓口から Child Session の操作役（Hand.cs）と配信の合成役（Stage.cs）へ、合成役から Child Session の取得役（Feeder.cs）へ使う。
/// 電文は 1 行の JSON で、要求は {id, operation, arguments}。切れたら、待っている要求をすべて断る。heard には、相手が頼まれずに知らせた、id のない電文を渡す。
/// </summary>
sealed class Link : IDisposable
{
    readonly Stream stream;
    readonly Action<JsonElement>? heard;
    readonly Lock gate = new();
    readonly Dictionary<int, TaskCompletionSource<JsonElement>> waiting = [];
    readonly TaskCompletionSource ended = new();
    readonly BlockingCollection<byte[]> outgoing = [];  // 書くのは専用のスレッド。操作役が固まって読まなくても、停止を選んだトレイを待たせない。
    int count;

    /// <summary>応答がないので切った。相手は固まっている。</summary>
    public bool Hung { get; private set; }

    public Link(Stream stream, Action<JsonElement>? heard = null)
    {
        (this.stream, this.heard) = (stream, heard);
        new Thread(Read) { IsBackground = true }.Start();
        new Thread(Write) { IsBackground = true }.Start();
    }

    /// <summary>切れるまで、limit ミリ秒を上限に待つ。切れたら真。</summary>
    public bool Wait(int limit) => ended.Task.Wait(limit);

    /// <summary>応答を待つ。limit ミリ秒で届かなければ、固まったとみなして切る。</summary>
    public JsonElement Ask(string operation, object arguments, int limit)
    {
        var reply = Begin(operation, arguments);
        if (!reply.Wait(limit))
            Hang();
        return Reply.Open(reply.Result);
    }

    /// <summary>待たずに頼む。返るのは応答の電文で、切れたら断りの電文になる（Reply.Open）。頼んだ順に届く。</summary>
    public Task<JsonElement> Begin(string operation, object arguments)
    {
        var reply = new TaskCompletionSource<JsonElement>(TaskCreationOptions.RunContinuationsAsynchronously);
        int id;
        lock (gate)
        {
            if (ended.Task.IsCompleted)
                throw new Refused("child_session_lost");
            waiting[id = ++count] = reply;
        }
        Send(new { id, operation, arguments });
        return reply.Task;
    }

    /// <summary>応答がないので、固まったとみなして切る。</summary>
    public void Hang()
    {
        Hung = true;
        Dispose();
    }

    /// <summary>応答を待たずに伝える。</summary>
    public void Tell(string operation, object arguments) => Send(new { id = 0, operation, arguments });

    void Send(object message)
    {
        try
        {
            outgoing.Add([.. JsonSerializer.SerializeToUtf8Bytes(message), (byte)'\n']);
        }
        catch (InvalidOperationException) { }  // もう切れている。
    }

    void Write()
    {
        try
        {
            foreach (var each in outgoing.GetConsumingEnumerable())
                stream.Write(each);
        }
        catch (Exception error) when (Pipes.Cut(error)) { }  // 切れたことは、読む側が伝える。
    }

    void Read()
    {
        try
        {
            using var reader = new StreamReader(stream);
            while (reader.ReadLine() is { } line)
            {
                var answer = JsonDocument.Parse(line).RootElement;
                if (!answer.TryGetProperty("id", out var id))
                {
                    heard?.Invoke(answer);
                    continue;
                }
                lock (gate)
                    if (waiting.Remove(id.GetInt32(), out var reply))
                        reply.SetResult(answer);
            }
        }
        catch (Exception error) when (Pipes.Cut(error) || error is JsonException) { }
        Dispose();
    }

    public void Dispose()
    {
        stream.Dispose();
        outgoing.CompleteAdding();
        lock (gate)
        {
            ended.TrySetResult();
            foreach (var reply in waiting.Values)  // 送った後なので、済んだかは分からない。
                reply.TrySetResult(JsonDocument.Parse(Reply.Refuse(0, new("child_session_lost", outcome: Outcome.Unknown))).RootElement);
            waiting.Clear();
        }
    }
}

/// <summary>同じ利用者のプロセスだけがつなげる、名前の付いたパイプ。画面が違ってもつながる。</summary>
static class Pipes
{
    const PipeOptions Ours = PipeOptions.CurrentUserOnly | PipeOptions.Asynchronous;  // Asynchronous でなければ、読む間に書けない。

    /// <summary>つながった相手が、同じ場所に組み立てた操作プログラムで、session の画面にいるか。版は違ってもよい。相手を調べられなければ偽。</summary>
    public static bool Known(NamedPipeServerStream server, uint session) => Known(server, session, out _);

    /// <summary>process は、相手の番号。</summary>
    public static bool Known(NamedPipeServerStream server, uint session, out uint process)
    {
        return PInvoke.GetNamedPipeClientProcessId(server.SafePipeHandle, out process) && PInvoke.ProcessIdToSessionId(process, out var found) && found == session
            && Same(process);
    }

    /// <summary>process が、同じ場所に組み立てた操作プログラムか。</summary>
    public static bool Same(uint process)
    {
        static string? Place(string? path) => Path.GetDirectoryName(Path.GetDirectoryName(path)) is { } folder ? Path.Combine(folder, Path.GetFileName(path)!) : null;
        return string.Equals(Place(Apps.Path(process)), Place(Environment.ProcessPath), StringComparison.OrdinalIgnoreCase);
    }

    public static NamedPipeServerStream Serve(string name) => new(name, PipeDirection.InOut, 1, PipeTransmissionMode.Byte, Ours);

    /// <summary>読み書きの途中で、相手かこちらが切った。</summary>
    public static bool Cut(Exception error) => error is IOException or ObjectDisposedException or OperationCanceledException;

    /// <summary>wait ミリ秒のうちにつながらなければ null。</summary>
    public static NamedPipeClientStream? Connect(string name, int wait)
    {
        var client = new NamedPipeClientStream(".", name, PipeDirection.InOut, Ours);
        try
        {
            client.Connect(wait);
            return client;
        }
        catch (Exception error) when (error is TimeoutException or IOException or UnauthorizedAccessException)
        {
            client.Dispose();
            return null;
        }
    }
}
