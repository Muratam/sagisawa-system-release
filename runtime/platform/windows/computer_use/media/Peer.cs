using System.Collections.Concurrent;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;

namespace ComputerUse.Media;

/// <summary>
/// 1 つの相手との接続。相手の offer 1 回と、こちらの answer 1 回で決まる。すべてのアドレスで待つ。
/// Changed と、線の heard は、部品のスレッドから呼ばれる。その中で Dispose を待つと互いに待ち合うので、閉じるのは別のスレッドで行う。
/// </summary>
sealed unsafe class Peer : IDisposable
{
    public enum Stage { New, Connecting, Connected, Disconnected, Failed, Closed }  // rtcState と同じ並び

    public delegate void Hearing(ReadOnlySpan<byte> packet);

    /// <summary>映像か音の 1 本。</summary>
    public sealed class Line(Peer peer, int id, Hearing heard)
    {
        public readonly Peer Peer = peer;
        public readonly int Id = id;
        public readonly Hearing Heard = heard;
        volatile bool open;

        /// <summary>送れる。</summary>
        public bool Open { get => open; set => open = value; }

        public void Send(ReadOnlySpan<byte> data)
        {
            fixed (byte* start = data)
                Rtc.rtcSendMessage(Id, start, data.Length);
        }

        /// <summary>時刻を付けて送る。相手は、この時刻で音と映像を合わせる。</summary>
        public void Send(ReadOnlySpan<byte> data, uint time)
        {
            Rtc.rtcSetTrackRtpTimestamp(Id, time);
            Send(data);
        }
    }

    const int Limit = 16 * 1024;  // SDP 1 件の上限（バイト）
    const int Gather = 3000;  // 候補を集める時間の上限（ミリ秒）
    const int Patience = 1500;  // 閉じるときに、相手からの次の電文を待つ時間（ミリ秒）。受信の報告は 1 秒ほどごとに届く。
    const int Settle = 50;  // 閉じる処理が、部品の別のスレッドで始まるまでの余裕（ミリ秒）
    const int Stored = 1024;  // 再送のために覚えておくパケットの数。6 Mbps で 1 秒余り

    static readonly ConcurrentDictionary<int, Peer> peers = [];
    static readonly ConcurrentDictionary<int, Line> lines = [];
    readonly List<Line> own = [];
    readonly ManualResetEventSlim gathered = new();
    readonly TaskCompletionSource parted = new(TaskCreationOptions.RunContinuationsAsynchronously);
    readonly int id;
    readonly Action<Stage> changed;
    int closed, parting;

    /// <summary>つながっている。</summary>
    public bool Connected { get; private set; }

    /// <summary>changed は、線が開くたびにも呼ぶ。</summary>
    public Peer(Action<Stage> changed)
    {
        this.changed = changed;
        var config = new Rtc.Config { Manual = 1, ForceMedia = 1, Certificate = 1, IceMux = 1 };  // Certificate の 1 は ECDSA
        // ポートの番号は決めず、0 のまま渡す。OS が選んだ 1 つを、すべての接続で使う（IceMux）。番号を決めるか、調べた番号を渡すと、Windows がファイアウォールの確認の画面を出す。
        // 受信の許可はないので、こちらから先に送って返事を通す。部品は、相手の候補を読めた時点で送り始める。
        id = Rtc.Must(Rtc.rtcCreatePeerConnection(&config));
        peers[id] = this;
        Rtc.rtcSetStateChangeCallback(id, &OnState);
        Rtc.rtcSetGatheringStateChangeCallback(id, &OnGathering);
    }

    /// <summary>受ける線を加える。heard には、届いた RTP と RTCP をそのまま渡す。</summary>
    public Line Receive(Media media, Hearing heard) => Add(media.Receiving(), heard);

    /// <summary>送る線を加える。heard には、相手からの RTCP を渡す。再送には、部品が自分で答える。</summary>
    public Line Send(Media media, Hearing heard)
    {
        var line = Add(media.Sending(), heard);
        fixed (byte* name = Media.Sender)
        {
            var init = new Rtc.Packetizer { Ssrc = media.Ssrc, Cname = name, Type = (byte)media.Type, Clock = media.Clock, Separator = 3 };  // 3 は、開始の印（00 00 01 と 00 00 00 01 の両方）で区切った H.264
            Rtc.Must(media.Video ? Rtc.rtcSetH264Packetizer(line.Id, &init) : Rtc.rtcSetOpusPacketizer(line.Id, &init));
        }
        Rtc.Must(Rtc.rtcChainRtcpSrReporter(line.Id));
        if (media.Video)
            Rtc.Must(Rtc.rtcChainRtcpNackResponder(line.Id, Stored));
        return line;
    }

    Line Add(string sdp, Hearing heard)
    {
        var line = new Line(this, Rtc.Must(Rtc.rtcAddTrack(id, sdp)), heard);
        lines[line.Id] = line;
        own.Add(line);
        Rtc.rtcSetOpenCallback(line.Id, &OnOpen);
        Rtc.rtcSetMessageCallback(line.Id, &OnMessage);
        return line;
    }

    /// <summary>線を加えた後に呼ぶ。候補を集め終えた answer を返す。.local の候補は、部品が OS の名前解決で読む。</summary>
    public string Answer(string offer)
    {
        if (offer.Length > Limit)
            throw new InvalidOperationException("offer が大きすぎる");
        Rtc.Must(Rtc.rtcSetRemoteDescription(id, offer, "offer"));
        Rtc.Must(Rtc.rtcSetLocalDescription(id, "answer"));
        gathered.Wait(Gather);
        var buffer = stackalloc byte[Limit];
        Rtc.Must(Rtc.rtcGetLocalDescription(id, buffer, Limit));
        return Marshal.PtrToStringUTF8((nint)buffer)!;
    }

    /// <summary>
    /// 相手に閉じたことを知らせて切る。すぐに送るのをやめて戻り、続きは裏で行う。知らせないと、視聴者の画面に最後の絵が 10 秒余り残る。
    /// 部品（0.25.1）は、知らせる処理を別のスレッドに頼んだ直後に接続を消すので、そのまま消すと、たいてい知らせる前になくなる。相手の電文を受けている間は消えないので、次の電文を待ち、その中で閉じる（Part）。
    /// </summary>
    public void Dispose()
    {
        if (Interlocked.Exchange(ref closed, 1) != 0)
            return;
        own.ForEach(each => each.Open = false);
        Task ready = Connected ? Task.WhenAny(parted.Task, Task.Delay(Patience)) : Task.CompletedTask;
        ready.ContinueWith(ended =>
        {
            foreach (var line in own)
            {
                Rtc.rtcDeleteTrack(line.Id);
                lines.TryRemove(line.Id, out _);
            }
            Rtc.rtcDeletePeerConnection(id);
            peers.TryRemove(id, out _);
        });
    }

    /// <summary>電文を受けている部品のスレッドで行う。戻ると、部品が続けて相手に知らせる。</summary>
    void Part()
    {
        if (Interlocked.Exchange(ref parting, 1) != 0)
            return;
        Rtc.rtcClosePeerConnection(id);
        Thread.Sleep(Settle);
        parted.SetResult();
    }

    /// <summary>閉じている途中の接続が、相手に知らせ終えるまで待つ。</summary>
    public static void Finish()
    {
        SpinWait.SpinUntil(() => peers.IsEmpty, Patience + 500);
        Rtc.rtcCleanup();
    }

    [UnmanagedCallersOnly(CallConvs = [typeof(CallConvCdecl)])]
    static void OnState(int peer, int state, void* _)
    {
        if (!peers.TryGetValue(peer, out var found) || found.closed != 0)
            return;
        found.Connected = (Stage)state == Stage.Connected;
        found.changed((Stage)state);
    }

    [UnmanagedCallersOnly(CallConvs = [typeof(CallConvCdecl)])]
    static void OnGathering(int peer, int state, void* _)
    {
        const int Complete = 2;
        if (state == Complete && peers.TryGetValue(peer, out var found))
            found.gathered.Set();
    }

    [UnmanagedCallersOnly(CallConvs = [typeof(CallConvCdecl)])]
    static void OnOpen(int track, void* _)
    {
        if (!lines.TryGetValue(track, out var line) || line.Peer.closed != 0)
            return;
        line.Open = true;
        line.Peer.changed(Stage.Connected);
    }

    [UnmanagedCallersOnly(CallConvs = [typeof(CallConvCdecl)])]
    static void OnMessage(int track, byte* data, int size, void* _)
    {
        if (size <= 0 || !lines.TryGetValue(track, out var line))  // 負なら、使わない文字列の電文
            return;
        if (line.Peer.closed == 0)
            line.Heard(new(data, size));
        else
            line.Peer.Part();
    }
}