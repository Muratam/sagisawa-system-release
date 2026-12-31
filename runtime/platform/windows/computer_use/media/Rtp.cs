using System.Buffers.Binary;
using System.Diagnostics;

namespace ComputerUse.Media;

/// <summary>RTP と RTCP（RFC 3550・4585）の読み書き</summary>
static class Rtp
{
    public const int Head = 12;
    public const byte SenderReport = 200, ReceiverReport = 201, Feedback = 205, Picture = 206;

    /// <summary>今の時刻（ミリ秒）</summary>
    public static long Now => Stopwatch.GetTimestamp() / (Stopwatch.Frequency / 1000);

    /// <summary>映像と音と同じ線で届く RTCP か。</summary>
    public static bool Control(ReadOnlySpan<byte> packet) => packet[1] is >= 192 and <= 223;

    public static ushort Sequence(ReadOnlySpan<byte> packet) => BinaryPrimitives.ReadUInt16BigEndian(packet[2..]);
    public static uint Time(ReadOnlySpan<byte> packet) => BinaryPrimitives.ReadUInt32BigEndian(packet[4..]);
    public static uint Ssrc(ReadOnlySpan<byte> packet) => BinaryPrimitives.ReadUInt32BigEndian(packet[8..]);
    public static bool Mark(ReadOnlySpan<byte> packet) => (packet[1] & 128) != 0;
    static int Sources(ReadOnlySpan<byte> packet) => Head + (packet[0] & 15) * 4;
    static bool Extended(ReadOnlySpan<byte> packet) => (packet[0] & 16) != 0;

    /// <summary>中身の範囲。帯域を探るための空のパケットなら、長さは 0</summary>
    public static Range Body(ReadOnlySpan<byte> packet)
    {
        var at = Sources(packet);
        if (Extended(packet))
            at += 4 + BinaryPrimitives.ReadUInt16BigEndian(packet[(at + 2)..]) * 4;
        return at..Math.Max(at, packet.Length - ((packet[0] & 32) != 0 ? packet[^1] : 0));
    }

    /// <summary>2 バイトの拡張 id の値</summary>
    public static ushort? Extension(ReadOnlySpan<byte> packet, int id)
    {
        var at = Sources(packet);
        if (!Extended(packet) || BinaryPrimitives.ReadUInt16BigEndian(packet[at..]) != 0xBEDE)
            return null;
        var end = at + 4 + BinaryPrimitives.ReadUInt16BigEndian(packet[(at + 2)..]) * 4;
        for (at += 4; at < end; at += packet[at] == 0 ? 1 : 2 + (packet[at] & 15))
            if (packet[at] >> 4 == id)
                return BinaryPrimitives.ReadUInt16BigEndian(packet[(at + 1)..]);
        return null;
    }

    /// <summary>RTCP の 1 通。length は 4 の倍数。to は、知らせる流れの番号。続きは 12 バイト目から書く。</summary>
    public static byte[] Report(byte kind, int count, int length, uint to)
    {
        var made = new byte[length];
        (made[0], made[1]) = ((byte)(0x80 | count), kind);
        BinaryPrimitives.WriteUInt16BigEndian(made.AsSpan(2), (ushort)(length / 4 - 1));
        BinaryPrimitives.WriteUInt32BigEndian(made.AsSpan(4), 1);  // こちらの番号。何でもよい。
        BinaryPrimitives.WriteUInt32BigEndian(made.AsSpan(8), to);
        return made;
    }

    /// <summary>RTCP の中に、キーフレームの求め（PLI か FIR）があるか。</summary>
    public static bool Asks(ReadOnlySpan<byte> packet)
    {
        for (; packet.Length >= 4; packet = packet[Math.Min(packet.Length, 4 + BinaryPrimitives.ReadUInt16BigEndian(packet[2..]) * 4)..])
            if (packet[1] == Picture && (packet[0] & 31) is 1 or 4)
                return true;
        return false;
    }
}

/// <summary>
/// 届いた時刻を、送る側に知らせる（draft-holmer-rmcat-transport-wide-cc-extensions-01）。Chrome はこれで帯域を推し量る。知らせないと、送る量が 1 Mbps ほどに留まる。
/// 番号は映像と音で通しなので、1 つの接続に 1 つだけ作る。
/// </summary>
sealed class Arrivals(Action<byte[]> reply)
{
    const int Every = 50;  // 知らせる間隔（ミリ秒）
    const int Most = 1000;  // 1 通に載せる数

    readonly Lock gate = new();
    readonly Dictionary<long, long> arrived = [];  // 通し番号 → 届いた時刻（250 マイクロ秒の単位）
    long next = -1, last, told;  // 次に知らせる番号、最後に届いた番号、最後に知らせた時刻
    byte count;

    /// <summary>ssrc は、今届いたパケットのもの。0 だと、Chrome は知らせを捨てる。</summary>
    public void Add(ushort serial, uint ssrc)
    {
        lock (gate)
            Keep(serial, ssrc);
    }

    void Keep(ushort serial, uint ssrc)
    {
        if (next < 0)
            next = last = 65536 + serial;
        var full = last + (short)(serial - (ushort)last);
        last = Math.Max(last, full);
        if (full >= next)  // 知らせ終えた番号が遅れて届いても、直さない。
            arrived[full] = Stopwatch.GetTimestamp() / (Stopwatch.Frequency / 4000);
        if (Rtp.Now - told >= Every && arrived.Count > 0)
            Tell(ssrc);
    }

    void Tell(uint ssrc)
    {
        told = Rtp.Now;
        if (last - next >= Most)
            next = last - Most + 1;
        var size = (int)(last - next + 1);
        var kinds = new int[(size + 6) / 7 * 7];  // 0 は届いていない、1 は間隔が 1 バイト、2 は 2 バイト
        var gaps = new List<byte>();
        var clock = Enumerable.Range(0, size).Where(each => arrived.ContainsKey(next + each)).Select(each => arrived[next + each]).First() / 256;  // 64 ミリ秒の単位
        var before = clock * 256;
        for (var each = 0; each < size; each++)
        {
            if (!arrived.TryGetValue(next + each, out var time))
                continue;
            var gap = (int)Math.Clamp(time - before, short.MinValue, short.MaxValue);
            before += gap;
            kinds[each] = gap is >= 0 and < 256 ? 1 : 2;
            if (kinds[each] == 2)
                gaps.Add((byte)(gap >> 8));
            gaps.Add((byte)gap);
        }
        var length = 20 + kinds.Length / 7 * 2 + gaps.Count;
        var report = Rtp.Report(Rtp.Feedback, 15, (length + 3) / 4 * 4, ssrc);
        BinaryPrimitives.WriteUInt16BigEndian(report.AsSpan(12), (ushort)next);
        BinaryPrimitives.WriteUInt16BigEndian(report.AsSpan(14), (ushort)size);
        BinaryPrimitives.WriteUInt32BigEndian(report.AsSpan(16), (uint)(clock & 0xFFFFFF) << 8 | count++);
        for (var at = 0; at < kinds.Length; at += 7)
        {
            var chunk = 0xC000;  // 2 ビットずつ、7 個の種類
            for (var each = 0; each < 7; each++)
                chunk |= kinds[at + each] << 12 - each * 2;
            BinaryPrimitives.WriteUInt16BigEndian(report.AsSpan(20 + at / 7 * 2), (ushort)chunk);
        }
        gaps.CopyTo(report, 20 + kinds.Length / 7 * 2);
        if (report.Length > length)
            (report[0], report[^1]) = ((byte)(report[0] | 32), (byte)(report.Length - length));
        arrived.Clear();
        next = last + 1;
        reply(report);
    }
}