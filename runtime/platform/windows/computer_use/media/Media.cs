using System.Text.RegularExpressions;

namespace ComputerUse.Media;

/// <summary>offer の 1 本のうち、使うものだけ。Type は RTP の種類の番号、Again は再送を運ぶ別の流れの種類、Serial は到着の時刻を返すための通し番号の拡張。ないものは 0。</summary>
sealed record Media(bool Video, string Mid, int Type, string Format, int Again, int Serial)
{
    const string TransportWide = "http://www.ietf.org/id/draft-holmer-rmcat-transport-wide-cc-extensions-01";
    const int Start = 4000;  // Chrome が送り始めるときの量（kbps）。任せると 300 kbps から始まり、上がるまで 10 秒以上かかる。

    public static ReadOnlySpan<byte> Sender => "sagisawa\0"u8;

    public uint Ssrc => Video ? 1u : 3;  // 接続ごとに別なので、重ならない。
    public uint Clock => Video ? 90000u : 48000;

    /// <summary>映像と音。H.264 と Opus がなければ例外</summary>
    public static (Media Video, Media Audio) Read(string offer)
    {
        var parts = Regex.Split(offer, @"\r?\n(?=m=)");
        return (Picture(parts.First(each => each.StartsWith("m=video"))), Sound(parts.First(each => each.StartsWith("m=audio"))));
    }

    static string Name(string part) => Regex.Match(part, @"a=mid:(\S+)").Groups[1].Value;

    /// <summary>到着の時刻を返せるなら、通し番号の拡張の番号</summary>
    static int Numbered(string part, int type) =>
        part.Contains($"a=rtcp-fb:{type} transport-cc") && Regex.Match(part, $@"a=extmap:(\d+)\S* {Regex.Escape(TransportWide)}") is { Success: true } found ? int.Parse(found.Groups[1].Value) : 0;

    static Media Sound(string part)
    {
        var type = int.Parse(Regex.Match(part, @"a=rtpmap:(\d+) opus/48000/2").Groups[1].Value);
        return new(false, Name(part), type, "minptime=10;useinbandfec=1;stereo=1;sprop-stereo=1", 0, Numbered(part, type));
    }

    static Media Picture(string part)
    {
        // 1 枚をいくつものパケットに分ける形（packetization-mode=1）を、High、Main、そのほかの順に選ぶ。
        string[] order = ["profile-level-id=64", "profile-level-id=4d", ""];
        var (type, format) = Regex.Matches(part, @"a=rtpmap:(\d+) H264/90000").Select(each => each.Groups[1].Value)
            .Select(each => (Type: each, Format: Regex.Match(part, $@"a=fmtp:{each} (\S+)").Groups[1].Value)).Where(each => each.Format.Contains("packetization-mode=1"))
            .MinBy(each => Array.FindIndex(order, each.Format.Contains));
        if (type is null)
            throw new InvalidOperationException("offer に H.264 がない");
        var again = Regex.Match(part, $@"a=fmtp:(\d+) apt={type}\b");
        return new(true, Name(part), int.Parse(type), format, again.Success ? int.Parse(again.Groups[1].Value) : 0, Numbered(part, int.Parse(type)));
    }

    /// <summary>受ける側の answer の 1 本</summary>
    public string Receiving() => Line("recvonly", Video ? $";x-google-start-bitrate={Start}" : "") + (Serial == 0 ? "" : $"a=extmap:{Serial} {TransportWide}\r\na=rtcp-fb:{Type} transport-cc\r\n");

    /// <summary>送る側の answer の 1 本。映像と音を同じ組（msid）にして、相手に合わせて再生させる。</summary>
    public string Sending()
    {
        string From(uint ssrc) => $"a=ssrc:{ssrc} cname:sagisawa\r\na=ssrc:{ssrc} msid:sagisawa {(Video ? "picture" : "sound")}\r\n";
        return Line("sendonly", "") + (Again == 0 ? "" : $"a=ssrc-group:FID {Ssrc} {Ssrc + 1}\r\n") + From(Ssrc) + (Again == 0 ? "" : From(Ssrc + 1));
    }

    string Line(string way, string more) => $"m={(Video ? "video" : "audio")} 9 UDP/TLS/RTP/SAVPF {Type}{(Again == 0 ? "" : $" {Again}")}\r\na=mid:{Mid}\r\na={way}\r\na=rtcp-mux\r\n"
        + $"a=rtpmap:{Type} {(Video ? "H264/90000" : "opus/48000/2")}\r\na=fmtp:{Type} {Format}{more}\r\n"
        + (Video ? $"a=rtcp-fb:{Type} nack\r\na=rtcp-fb:{Type} nack pli\r\na=rtcp-fb:{Type} ccm fir\r\n" : "")
        + (Again == 0 ? "" : $"a=rtpmap:{Again} rtx/90000\r\na=fmtp:{Again} apt={Type}\r\n");
}