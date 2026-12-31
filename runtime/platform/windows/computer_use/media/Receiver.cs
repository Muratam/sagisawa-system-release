using System.Buffers.Binary;

namespace ComputerUse.Media;

/// <summary>
/// 受ける 1 本の流れ。届いた RTP を番号の順に並べて渡し、欠けた映像は再送してもらう。受信の状況も相手に知らせる。
/// libdatachannel の受信には、並べ直しも再送の要求もなく、2% の欠けで 1 枚も映らなくなるので、ここで行う。
/// </summary>
sealed class Receiver(Media media, Arrivals arrivals, Action<byte[]> reply, Receiver.Ordered ordered)
{
    /// <summary>lost は、この前で諦めたパケットの数</summary>
    public delegate void Ordered(ReadOnlySpan<byte> body, bool mark, int lost);

    sealed class Hole(long since) { public readonly long Since = since; public long Asked; }

    const int Room = 4096;  // 並べ直す間に持てるパケットの数。Holes より十分に大きくする。
    const int Holes = 1024;  // 覚えておく、欠けた番号の数。超えたら、全部を諦めて新しい所から続ける。
    const int Batch = 250;  // 1 通で求める数。1 つのパケットに収める。
    const int Again = 30;  // 再送を求め直す間隔（ミリ秒）
    const int Plead = 300;  // キーフレームを求め直す間隔（ミリ秒）
    const int Every = 500;  // 受信の状況を知らせる間隔（ミリ秒）
    readonly int patience = media.Video ? 250 : 40;  // 欠けた分を待つ時間（ミリ秒）。音は、ためておく長さ（Inlet.cs）より短くする。

    readonly Lock gate = new();
    readonly byte[]?[] waiting = new byte[Room][];
    readonly Dictionary<ushort, Hole> holes = [];
    bool started;
    ushort next, highest;  // 次に渡す番号と、届いた中で一番先の番号
    int lost;
    uint ssrc, first, cycles, count, expectedBefore, countBefore;
    double jitter, transit;
    long pleaded, reported, sentAt;
    uint sent;  // 相手の最後の報告の時刻（NTP の真ん中の 32 ビット）

    /// <summary>キーフレームが要る。真の間、求め続ける。</summary>
    public volatile bool Wanting = media.Video;

    /// <summary>最後に何かが届いた時刻</summary>
    public long Heard { get; private set; } = Rtp.Now;

    public void Take(ReadOnlySpan<byte> packet)
    {
        if (packet.Length < Rtp.Head)
            return;
        lock (gate)
        {
            var now = Heard = Rtp.Now;
            if (Rtp.Control(packet))
            {
                if (packet[1] == Rtp.SenderReport && packet.Length >= 14)
                    (sent, sentAt) = (BinaryPrimitives.ReadUInt32BigEndian(packet[10..]), now);
                return;
            }
            if (media.Serial != 0 && Rtp.Extension(packet, media.Serial) is { } serial)
                arrivals.Add(serial, Rtp.Ssrc(packet));  // 初めは再送の流れの空のパケットだけが届き、映像の番号はまだ分からない。
            if (media.Again != 0 && (packet[1] & 127) == media.Again)
            {
                if (Restore(packet) is not { } original)
                    return;
                packet = original;
            }
            Keep(packet, now);
            Drain(now);
            Ask(now);
        }
    }

    /// <summary>何も届かない間も、時々呼ぶ。</summary>
    public void Tick()
    {
        lock (gate)
        {
            if (!started)
                return;
            Drain(Rtp.Now);
            Ask(Rtp.Now);
        }
    }

    /// <summary>再送の包み（RFC 4588）を解き、元のパケットに戻す。中身がなければ null</summary>
    byte[]? Restore(ReadOnlySpan<byte> packet)
    {
        var body = packet[Rtp.Body(packet)];
        if (!started || body.Length <= 2)
            return null;
        byte[] made = [.. packet[..Rtp.Head], .. body[2..]];
        (made[0], made[1]) = (0x80, (byte)(packet[1] & 128 | media.Type));
        body[..2].CopyTo(made.AsSpan(2));
        BinaryPrimitives.WriteUInt32BigEndian(made.AsSpan(8), ssrc);
        return made;
    }

    void Keep(ReadOnlySpan<byte> packet, long now)
    {
        var sequence = Rtp.Sequence(packet);
        ssrc = Rtp.Ssrc(packet);
        if (!started)
            (started, next, highest, first) = (true, sequence, sequence, sequence);
        count++;
        var gap = now * (media.Clock / 1000) - Rtp.Time(packet);
        if (transit != 0)
            jitter += (Math.Min(Math.Abs(gap - transit), media.Clock) - jitter) / 16;
        transit = gap;
        var ahead = (short)(sequence - highest);
        if (ahead <= 0)
            holes.Remove(sequence);
        else
        {
            if (holes.Count + ahead > Holes)
            {
                holes.Clear();
                Array.Clear(waiting);
                lost += (ushort)(sequence - next);
                next = sequence;
            }
            else
                for (var each = (ushort)(highest + 1); each != sequence; each++)
                    holes[each] = new(now);
            if (sequence < highest)
                cycles += 65536;
            highest = sequence;
        }
        if ((short)(sequence - next) >= 0)  // 諦めた後に届いたものは、使わない。
            waiting[sequence % Room] = packet.ToArray();
    }

    void Drain(long now)
    {
        while (true)
        {
            ref var place = ref waiting[next % Room];
            if (place is { } packet && Rtp.Sequence(packet) == next)
            {
                place = null;
                next++;
                var body = packet.AsSpan(Rtp.Body(packet));
                if (body.Length == 0)
                    continue;
                ordered(body, Rtp.Mark(packet), lost);
                lost = 0;
                continue;
            }
            if (!holes.TryGetValue(next, out var hole) || now - hole.Since < patience)
                return;
            holes.Remove(next);
            next++;
            lost++;
        }
    }

    void Ask(long now)
    {
        if (media.Video)
        {
            var wanted = holes.Where(each => now - each.Value.Asked >= Again).Take(Batch).ToList();
            if (wanted.Count > 0)
            {
                var nack = Rtp.Report(Rtp.Feedback, 1, 12 + wanted.Count * 4, ssrc);
                for (var each = 0; each < wanted.Count; each++)
                {
                    BinaryPrimitives.WriteUInt16BigEndian(nack.AsSpan(12 + each * 4), wanted[each].Key);
                    wanted[each].Value.Asked = now;
                }
                reply(nack);
            }
            if (Wanting && now - pleaded >= Plead)
            {
                pleaded = now;
                reply(Rtp.Report(Rtp.Picture, 1, 12, ssrc));
            }
        }
        if (now - reported < Every)
            return;
        reported = now;
        var expected = cycles + highest - first + 1;
        var (span, got) = (expected - expectedBefore, count - countBefore);
        (expectedBefore, countBefore) = (expected, count);
        var report = Rtp.Report(Rtp.ReceiverReport, 1, 32, ssrc);
        BinaryPrimitives.WriteUInt32BigEndian(report.AsSpan(12), (uint)Math.Clamp((long)expected - count, 0, 0x7FFFFF));
        report[12] = (byte)(span > got ? Math.Min(255, (span - got) * 256 / span) : 0);
        BinaryPrimitives.WriteUInt32BigEndian(report.AsSpan(16), cycles + highest);
        BinaryPrimitives.WriteUInt32BigEndian(report.AsSpan(20), (uint)jitter);
        BinaryPrimitives.WriteUInt32BigEndian(report.AsSpan(24), sent);
        BinaryPrimitives.WriteUInt32BigEndian(report.AsSpan(28), sent == 0 ? 0 : (uint)((now - sentAt) * 65536 / 1000));
        reply(report);
    }
}

/// <summary>順に並んだ RTP の中身から、H.264 の 1 枚ずつを組み立てる（RFC 6184）。欠けた 1 枚と、その後の次のキーフレームまでは渡さない。渡すと、乱れた絵が残る。</summary>
sealed class Frames
{
    const byte Parameters = 7, Several = 24, Split = 28;  // SPS、いくつかをまとめたもの、1 つを分けたもの

    byte[] frame = new byte[1 << 18];
    int length;
    bool whole = true, key;

    /// <summary>次のキーフレームまで、渡せるものがない。</summary>
    public bool Wanting { get; set; } = true;

    /// <summary>1 枚がそろったら返す。</summary>
    public byte[]? Add(ReadOnlySpan<byte> body, bool mark, int lost)
    {
        if (lost > 0)
            (whole, Wanting) = (false, true);
        switch (body[0] & 31)
        {
            case Several:
                for (var left = body[1..]; left.Length > 2;)
                {
                    var end = Math.Min(left.Length, 2 + BinaryPrimitives.ReadUInt16BigEndian(left));
                    Start(left[2..end]);
                    left = left[end..];
                }
                break;
            case Split when body.Length > 2:
                if ((body[1] & 128) != 0)  // 分けたうちの最初
                    Start([(byte)(body[0] & 0xE0 | body[1] & 31)]);
                Put(body[2..]);
                break;
            default:
                Start(body);
                break;
        }
        if (!mark)
            return null;
        var done = whole && (key || !Wanting) ? frame[..length] : null;
        if (done is not null)
            Wanting = false;
        (length, whole, key) = (0, true, false);
        return done;
    }

    void Start(ReadOnlySpan<byte> unit)
    {
        if (unit.Length > 0 && (unit[0] & 31) == Parameters)  // キーフレームは、いつもここから始まる。前が欠けていてもよい。
        {
            if (!whole)
                length = 0;
            whole = key = true;
        }
        Put([0, 0, 0, 1]);
        Put(unit);
    }

    void Put(ReadOnlySpan<byte> data)
    {
        while (length + data.Length > frame.Length)
            Array.Resize(ref frame, frame.Length * 2);
        data.CopyTo(frame.AsSpan(length));
        length += data.Length;
    }
}