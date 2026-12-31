using System.Collections.Concurrent;
using System.Net.Sockets;
using System.Text.Json;
using ComputerUse.Media;

namespace ComputerUse;

/// <summary>本人がトレイで選んだ状態。電文では小文字で書く。</summary>
enum Choice { Off, Connected, Stopped }

/// <summary>ランタイムとの接続。電文の形は runtime/computer_use/connection.py にある。</summary>
sealed class Channel : IDisposable
{
    const string Ping = "ping";

    static readonly JsonSerializerOptions Names = new(JsonSerializerDefaults.Web);

    readonly NetworkStream stream;
    readonly StreamReader reader;
    readonly BlockingCollection<byte[]> outgoing = [];  // 書くのは専用のスレッド。ランタイムが固まって読まなくても、緊急停止と許可の画面を待たせない。
    readonly int limit;
    readonly Dictionary<string, string> unreadable = [];  // 管理するホスト → 最後の want を読めなかった理由。読むスレッドだけが使う。
    volatile Choice choice;

    public string Address { get; }
    public string Name { get; }
    public Choice Choice => choice;
    /// <summary>操作を受け付ける別のホストの名前</summary>
    public string[] Peers { get; }
    /// <summary>前に Keep で預けたもの。なければ null。</summary>
    public Decisions? Permits { get; }

    public Channel(string address)
    {
        Address = address;
        var socket = new Socket(AddressFamily.Unix, SocketType.Stream, ProtocolType.Unspecified);
        socket.Connect(new UnixDomainSocketEndPoint(address));
        stream = new NetworkStream(socket, ownsSocket: true);
        reader = new StreamReader(stream);
        var first = JsonDocument.Parse(reader.ReadLine() ?? throw new EndOfStreamException()).RootElement;
        Name = first.GetProperty("name").GetString()!;
        choice = Enum.Parse<Choice>(first.GetProperty("choice").GetString()!, ignoreCase: true);
        limit = first.GetProperty("limit").GetInt32();
        Peers = first.GetProperty("peers").Deserialize<string[]>()!;
        Permits = first.GetProperty("permits").Deserialize<Decisions>(Names);
    }

    /// <summary>
    /// 要求を受け付け始める。operations は、本人が接続している間だけ呼ぶ。standing は、いつでも呼ぶ。accept には、配信の want を、届いた順に、管理するホストの名前と渡す。
    /// alive は、画面が動いていることを確かめ、動いている会話と、終わったと分かっていない会話の一覧を受け取る。固まっていれば戻らない。ended は切れたときに 1 度呼ぶ。
    /// </summary>
    public void Start(Dictionary<string, Func<JsonElement, object?>> operations, Dictionary<string, Func<JsonElement, object?>> standing, Action<string, Want> accept, Action<HashSet<string>, HashSet<string>> alive, Action ended)
    {
        new Thread(Write) { IsBackground = true }.Start();
        new Thread(() =>
        {
            try
            {
                while (reader.ReadLine() is { } line)
                {
                    var request = JsonDocument.Parse(line).RootElement;
                    if (request.TryGetProperty("stream", out var stream))
                        Take(stream, accept);
                    else
                        Task.Run(() => Answer(request, operations, standing, alive));
                }
            }
            catch (IOException) { }
            ended();
        }) { IsBackground = true }.Start();
    }

    /// <summary>配信の want を渡す。読めなければ捨て、前の want のまま続ける。期限（Streams.cs の Expiry）は延びない。同じ want は 20 秒ごとに届くので、同じ理由は 1 回だけログに残す。</summary>
    void Take(JsonElement stream, Action<string, Want> accept)
    {
        var from = "";
        try
        {
            from = stream.GetProperty("from").GetString() ?? throw new JsonException("from が null");
            var want = stream.GetProperty("want").Deserialize<Want>(Wire.Names) ?? throw new JsonException("want が null");
            unreadable.Remove(from);
            accept(from, want);
        }
        catch (Exception error) when (error is JsonException or InvalidOperationException or KeyNotFoundException)
        {
            var why = (error as JsonException)?.Path ?? error.Message;
            if (unreadable.GetValueOrDefault(from) != why)
                Log.Say(Texts.Unreadable(from, why));
            unreadable[from] = why;
        }
    }

    /// <summary>本人の操作。送る前から効く。halt は、送るより先に行う。</summary>
    public void Choose(Choice chosen, Action halt)
    {
        choice = chosen;
        halt();
        Send(JsonSerializer.SerializeToUtf8Bytes(new { choice = chosen.ToString().ToLowerInvariant() }));
    }

    /// <summary>許可の設定を預け、次の起動で受け取る。asks は、番号のある依頼の全部。</summary>
    public void Keep(Decisions permits, List<Asked> asks) => Send(JsonSerializer.SerializeToUtf8Bytes(new { permits, asks }, Names));

    /// <summary>配信の have を、管理するホスト from に返す。</summary>
    public void Report(string from, byte[] have) => Send(JsonSerializer.SerializeToUtf8Bytes(new { stream = new { from, have = JsonDocument.Parse(have).RootElement } }, Names));

    void Answer(JsonElement request, Dictionary<string, Func<JsonElement, object?>> operations, Dictionary<string, Func<JsonElement, object?>> standing, Action<HashSet<string>, HashSet<string>> alive)
    {
        var id = request.GetProperty("id").GetInt32();
        var name = request.GetProperty("operation").GetString()!;
        var arguments = request.GetProperty("arguments");
        HashSet<string> Owners(string name) => [.. arguments.GetProperty(name).EnumerateArray().Select(each => each.GetString()!)];
        var answer = Reply.Of(id, () =>
        {
            if (name == Ping)
                alive(Owners("present"), Owners("known"));
            else if (standing.TryGetValue(name, out var always))
                return always(arguments);
            else if (Choice != Choice.Connected)
                throw new Refused("stopped");
            else
                return operations.TryGetValue(name, out var run) ? run(arguments) : throw new Refused("unknown");
            return null;
        }, Names);
        Send(answer.Length <= limit ? answer : Reply.Refuse(id, new("large", outcome: Outcome.Unknown), Names));
    }

    void Send(byte[] message) => outgoing.Add([.. message, (byte)'\n']);

    void Write()
    {
        try
        {
            foreach (var each in outgoing.GetConsumingEnumerable())
                stream.Write(each);
        }
        catch (IOException) { }  // 切れたことは、読む側が ended で伝える。
    }

    public void Dispose() => stream.Dispose();
}
