using System.Text.Json;
using System.Text.Json.Serialization;
using ComputerUse.Media;

namespace ComputerUse;

// 配信の電文。形の全体は runtime/streaming/manager.py にある。
// 管理するホスト → 窓口（Streams.cs）は want、逆は have。窓口 → 合成役（Stage.cs）は Scene、逆は Shown。合成役 → Child Session の取得役（Feeder.cs）は Order、逆は Seen。
// どれも今の全部で、差分や取り消しはない。

static class Wire
{
    /// <summary>配信の電文の書き方。</summary>
    public static readonly JsonSerializerOptions Names = new(JsonSerializerDefaults.Web)
    {
        Converters = { new JsonStringEnumConverter<Fit>(JsonNamingPolicy.CamelCase) }, RespectNullableAnnotations = true, RespectRequiredConstructorParameters = true,  // 欠けた項目は、使う所ではなく、読む所で見つける。
    };
}

/// <summary>あるべき姿。Key は管理するホストが付けた番号で、許可を尋ねる番号を兼ねる。Window は、前に have で返した窓で、あれば Number は見ない。Pointer は、操作の位置を知らせてほしいか。</summary>
sealed record Want(WantSource[] Sources, WantStream[] Streams);
sealed record WantSource(string Key, string Type, long Number, string? Pin, string Owner, string Who, Description? Offer, [property: JsonPropertyName("seen_at")] string? SeenAt, bool Pointer = false, Known? Window = null);
sealed record WantStream(string Id, string Name, int Width, int Height, int Fps, string Background, double Volume, Part[] Windows, Viewer[] Viewers, Keep? History = null);

/// <summary>番号から決めた窓。番号は起動し直すと変わるので、管理するホストに預け、同じ窓かを確かめるのに使う。ChildSession なら Child Session の窓。預けた記録になければ、普段の画面の窓とみなす。</summary>
sealed record Known(Identity Identity, Living Inside, bool ChildSession = false);

/// <summary>配信の中の 1 枚。Source は、WantSource の Key。</summary>
sealed record Part(string Source, Place Rect, int Z, Fit Fit, bool Visible, double Volume);
sealed record Place(int X, int Y, int Width, int Height);

/// <summary>今の姿。Shareable は、会話に見せてよいか。Target は、許可を待っているアプリの名前。Offer はタブを取得する側だけが使う。Number と Window は、結び付けた窓の今の番号と、起動し直した後に確かめる材料。Pointer は最近の操作で、古い順。頼まれていなければ、項目もない。</summary>
sealed record Have(HaveSource[] Sources, HaveStream[] Streams);
sealed record HaveSource(string Key, string? Pin, string Status, string? Reason, bool Shareable, string? Target, int? Width, int? Height, Description? Offer, Description? Answer, int? Number = null, Known? Window = null,
                         [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] HaveAct[]? Pointer = null);
sealed record HaveStream(string Id, string Pin, string Status, string? Reason, ViewerState[] Viewers, Kept History);

/// <summary>1 つの操作。At は Unix 時刻（ミリ秒）で、ソースの中で必ず増える。X・Y は、窓の絵の左上を 0、右下を 1 とした割合。</summary>
sealed record HaveAct(long At, string Action, double X, double Y);

/// <summary>合成役にさせること。載せるのは、許可があって、止められていない物だけ。</summary>
sealed record Scene(Taken[] Windows, Tab[] Tabs, WantStream[] Streams, Readable Readable);
sealed record Tab(string Key, Description? Offer);

/// <summary>取る窓。Inside は中身のプロセスで、音はここから取る。ChildSession なら Child Session の窓。</summary>
sealed record Taken(string Key, bool ChildSession, Identity Identity, Living Inside);

/// <summary>読む許可のあるアプリ。Newcomer は、決めていないアプリの扱い。Revoked は、ユーザーがどれかのアプリの許可を狭めて、読めなくした回数で、すぐに許可し直しても分かるように数える。</summary>
sealed record Readable(bool Newcomer, Dictionary<string, bool> Apps, int Revoked)
{
    public bool Allows(App app) => !app.Closed && (Apps.TryGetValue(app.Key, out var found) ? found : Newcomer);
    public bool Denies(App app) => Apps.TryGetValue(app.Key, out var found) && !found;
}

/// <summary>合成役の今の様子。Feed は、Child Session の取得役を使うなら、待っているパイプの名前。</summary>
sealed record Shown(SourceState[] Sources, StreamState[] Streams, string? Feed);
sealed record SourceState(string Key, string Status, string? Reason = null, int? Width = null, int? Height = null, Description? Answer = null);
sealed record StreamState(string Id, string? Trouble, ViewerState[] Viewers, Kept History);

/// <summary>履歴から取り出す頼み。Start と End は、静止画なら null。Times は静止画の時刻で、ほかは null。Hold は、確保した区間から取るときの番号</summary>
sealed record Taking(string From, string Stream, string History, string? Hold, string Kind, long? Start, long? End, long[]? Times);

/// <summary>Child Session の取得役にさせること。Gpu は、合成役が使う GPU の番号。Groups は、配信ごとの、音を取る窓のプロセス。</summary>
sealed record Order(long Gpu, Taken[] Windows, uint[][] Groups, Readable Readable);

/// <summary>Child Session の取得役が見た、窓 1 つの今の姿。Slot は、絵があれば Shared の中の番号。</summary>
sealed record Seen(SourceState State, int? Slot, Shared? Shared);

/// <summary>要求を受ける側の接続。1 行の JSON を読み書きする。頼む側は Link（Link.cs）。</summary>
sealed class Served(System.IO.Stream stream)
{
    readonly Lock gate = new();

    /// <summary>切れるまで、届いた順に渡す。</summary>
    public void Read(Action<JsonElement> heard)
    {
        try
        {
            using var reader = new StreamReader(stream);
            while (reader.ReadLine() is { } line)
                heard(JsonDocument.Parse(line).RootElement);
        }
        catch (Exception error) when (Pipes.Cut(error) || error is JsonException) { }  // 相手が書く途中で切れると、1 行が途中までになる。
    }

    /// <summary>応答か、頼まれずに知らせる電文。切れていれば、何もしない。</summary>
    public void Send(byte[] message)
    {
        try
        {
            lock (gate)
                stream.Write([.. message, (byte)'\n']);
        }
        catch (Exception error) when (Pipes.Cut(error)) { }  // 読む側が気づく。
    }

    public void Send(object message) => Send(JsonSerializer.SerializeToUtf8Bytes(message, Wire.Names));
}
