namespace ComputerUse.Media;

// 合成（Stage.cs と Mixer.cs）と WebRTC の側の境目。WebRTC の側は、Edge.Open が返す IWebRtc を実装する。合成の側は、この形だけを知る。
//
// - ID3D11Texture2D は、nint のポインタで渡す。参照は増やさない。
// - 時刻は Stopwatch.GetTimestamp の値。映像と音で同じ時計を使う。
// - 音は 48kHz・2 チャンネル・32 ビットの小数を交互に並べたもので、1 回に 10 ミリ秒（SoundBuffer.Block）。
// - Sound と State のほかは、合成のスレッドから呼ぶ。すぐに戻ること。Sound はミックスのスレッドから、State はどのスレッドからも読む。
// - changed は、State・Viewers・Trouble・Wanted のどれかが変わるたびに、どのスレッドから呼んでもよい。
// - 失敗は、GPU が失われたときのほかは、例外にせず、State か Trouble で知らせる。

/// <summary>SDP。Id は、送る側がつなぐたびに付ける。</summary>
public sealed record Description(string Id, string Sdp);

/// <summary>視聴者 1 人。</summary>
public sealed record Viewer(string Id, string Offer);

/// <summary>Status は answered・connected・closed。closed にした視聴者は、管理するホストが次の want から外す。</summary>
public sealed record ViewerState(string Id, string Status, string? Answer);

/// <summary>履歴の頼み方。Id が変わったら、前の分を全部捨てて、始めから録る。</summary>
public sealed record Keep(string Id, int Seconds, WantHold[] Holds);

/// <summary>履歴から確保しておく区間。Start と End は、Stopwatch をミリ秒にしたもの。</summary>
public sealed record WantHold(string Id, long Start, long End);

/// <summary>履歴の今の様子。Id は、録っていなければ null</summary>
public sealed record Kept(string? Id, KeptHold[] Holds);

/// <summary>Status は held・gone。gone は、範囲になかったか、容量のために捨てた。</summary>
public sealed record KeptHold(string Id, string Status, long Start, long End);

/// <summary>Status と Reason は、取り決めの SourceStatus と理由の語。Answer の Id は、答えた offer と同じ。</summary>
public sealed record TabState(string Status, string? Reason, Description? Answer);

/// <summary>重ねる絵。中身は、テクスチャの左上から Width × Height。形式は B8G8R8A8。透けた所は、奥の絵が見える（色は、透けた分を掛けてあるもの）。</summary>
public readonly record struct Picture(nint Texture, int Width, int Height);

public interface IWebRtc : IDisposable
{
    /// <summary>Chrome のタブ 1 つを受ける。続けて Use と Set を呼ぶ。</summary>
    ITab Receive(Action changed);

    /// <summary>配信 1 つを配る。続けて Use と Set を呼ぶ。</summary>
    IOutlet Send(Action changed);
}

/// <summary>受けている Chrome のタブ。Dispose したら、接続を切る。</summary>
public interface ITab : IDisposable
{
    /// <summary>want が届くたびに呼ぶ。offer の Id が前と違えば、前の接続を捨てて答え直す。</summary>
    void Set(Description? offer);

    /// <summary>使う GPU。初めと、GPU を作り直すたびに呼ぶ。前の GPU で作った物は、届いていた絵も含めて、ここで捨てる。接続は保つ。</summary>
    void Use(Gpu gpu);

    TabState State { get; }

    /// <summary>今の絵。最後の Use の GPU で作ったものだけを返し、まだなければ null。次に Take か Use か Dispose を呼ぶまで、書き換えずに残す。</summary>
    Picture? Take();

    /// <summary>届いた音を書き込む先。</summary>
    SoundBuffer Sound { get; }
}

/// <summary>1 つの配信のエンコードと視聴者。エンコードは 1 回で、全員に同じものを配る。</summary>
public interface IOutlet : IDisposable
{
    /// <summary>want が届くたびに呼ぶ。いなくなった視聴者は、すぐに切る。</summary>
    void Set(IReadOnlyList<Viewer> viewers);

    /// <summary>使う GPU と、映像の大きさ・fps。初めと、変わるたびに呼ぶ。エンコーダだけを作り直し、視聴者の接続は保つ。</summary>
    void Use(Gpu gpu, int width, int height, int fps);

    /// <summary>履歴。持てなければ null</summary>
    History? History { get; }

    /// <summary>映像と音が要るか。視聴者がいるか、履歴を録る間は真。偽の間は、合成もミックスもせず、Show と Sound を呼ばない。</summary>
    bool Wanted { get; }

    /// <summary>1 コマ。nv12 は、BT.709（16〜235）の NV12。戻った後に書き換えるので、続けて使うなら写す。</summary>
    void Show(nint nv12, long time);

    /// <summary>10 ミリ秒の音。</summary>
    void Sound(ReadOnlySpan<float> samples, long time);

    IReadOnlyList<ViewerState> Viewers { get; }

    /// <summary>続けられない理由（取り決めの encoder か failed）。なければ null。</summary>
    string? Trouble { get; }
}

public static class Edge
{
    /// <summary>部品（DLL など）が使えるかを、ここで確かめ切る。使えなければ、直し方が分かる文の例外にする。合成役はそれをログに残し、Broken で続ける。</summary>
    public static IWebRtc Open() => new WebRtc();

    /// <summary>部品が使えないときの代わり。配信もタブも failed と答え、1 コマだけは描ける。</summary>
    public static IWebRtc Broken() => new Missing();

    /// <summary>何も受けず、何も配らない。タブは使えない、視聴者は切れたと答える。</summary>
    sealed class Missing : IWebRtc, ITab, IOutlet
    {
        IReadOnlyList<ViewerState> viewers = [];

        public ITab Receive(Action changed) => this;
        public IOutlet Send(Action changed) => new Missing();
        public void Set(Description? offer) { }
        public void Set(IReadOnlyList<Viewer> given) => viewers = [.. given.Select(each => new ViewerState(each.Id, "closed", null))];
        public void Use(Gpu gpu) { }
        public void Use(Gpu gpu, int width, int height, int fps) { }
        public TabState State { get; } = new("unavailable", "failed", null);
        public Picture? Take() => null;
        public SoundBuffer Sound { get; } = new(0);
        public History? History => null;
        public bool Wanted => false;
        public void Show(nint nv12, long time) { }
        void IOutlet.Sound(ReadOnlySpan<float> samples, long time) { }
        public IReadOnlyList<ViewerState> Viewers => viewers;
        public string? Trouble => "failed";
        public void Dispose() { }
    }
}