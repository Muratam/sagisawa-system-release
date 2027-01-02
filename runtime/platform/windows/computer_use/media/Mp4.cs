using System.Buffers.Binary;
using System.Diagnostics;
using System.Text;

namespace ComputerUse.Media;

/// <summary>
/// MP4（ISO/IEC 14496-12・15 と、Opus の入れ方）を作る。エンコード済みの映像 1 本と音 1 本を、そのまま入れる。Windows 標準の書き出しは、Opus を入れられない。
/// 音と映像の始まりは、音の区切り（20 ミリ秒）の分だけ揃わない。編集リストは読まない相手がいるので使わず、時刻の 0 を音の始まりにし、最初の 1 枚だけを早く出す。ほかの絵と音は、元の時刻のまま並ぶ。
/// </summary>
static class Mp4
{
    const int Clock = 90000;
    static readonly int[] Matrix = [0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000];  // 回転も拡大もしない。

    static byte[] Box(string name, params byte[][] parts) => [.. Ints(8 + parts.Sum(each => each.Length)), .. Encoding.ASCII.GetBytes(name), .. parts.SelectMany(each => each)];

    static byte[] Ints(params ReadOnlySpan<int> values)
    {
        var made = new byte[values.Length * 4];
        for (var each = 0; each < values.Length; each++)
            BinaryPrimitives.WriteInt32BigEndian(made.AsSpan(each * 4), values[each]);
        return made;
    }

    static byte[] Shorts(params ReadOnlySpan<int> values)
    {
        var made = new byte[values.Length * 2];
        for (var each = 0; each < values.Length; each++)
            BinaryPrimitives.WriteInt16BigEndian(made.AsSpan(each * 2), (short)values[each]);
        return made;
    }

    /// <summary>開始の印（00 00 01）で区切った H.264 の、1 つずつの範囲</summary>
    static List<Range> Units(ReadOnlySpan<byte> data)
    {
        ReadOnlySpan<byte> mark = [0, 0, 1];
        var found = new List<Range>();
        for (var start = data.IndexOf(mark) + 3; start >= 3;)
        {
            var next = data[start..].IndexOf(mark);
            var end = next < 0 ? data.Length : start + next;
            found.Add(start..(start + data[start..end].TrimEnd((byte)0).Length));
            start = next < 0 ? 0 : end + 3;
        }
        return found;
    }

    /// <summary>映像は groups の初めから end まで。limit バイトを超えるなら例外</summary>
    public static byte[] Write(List<Group> groups, List<Piece> sounds, long end, long limit)
    {
        const int Slice = 1, Key = 5, Parameters = 7, Picture = 8;  // H.264 の単位の種類
        byte[] sps = [], pps = [];
        int At(long time, int clock) => (int)(Math.Max(0, time - sounds[0].Time) * clock / Stopwatch.Frequency);
        var frames = new List<(byte[] Data, List<Range> Units, int Size)>();
        var (starts, chunks) = (new List<int>(), new List<(int Frames, int Packets)>());  // chunks は、まとまりごとの映像の枚数と、同じ頃の音の数
        for (var (each, packets) = (0, 0); each < groups.Count; each++)
        {
            var before = frames.Count;
            foreach (var (time, data) in groups[each].Pictures.Where(one => one.Time < end))
            {
                var kept = new List<Range>();
                foreach (var unit in Units(data))
                    switch (data[unit.Start.Value] & 31)
                    {
                        case Parameters: sps = data[unit]; break;  // ファイルの頭に、1 回だけ書く。
                        case Picture: pps = data[unit]; break;
                        case Slice or Key: kept.Add(unit); break;
                    }
                starts.Add(frames.Count == 0 ? 0 : At(time, Clock));
                frames.Add((data, kept, kept.Sum(unit => 4 + unit.End.Value - unit.Start.Value)));
            }
            var until = each + 1 == groups.Count ? sounds.Count : sounds.Count(one => one.Time < groups[each + 1].Began);
            chunks.Add((frames.Count - before, until - packets));
            packets = until;
        }
        var size = frames.Sum(each => (long)each.Size) + sounds.Sum(each => (long)each.Data.Length);
        if (size > limit)
            throw new InvalidOperationException($"{limit / 1_000_000} MB を超える");

        var type = Box("ftyp", "isom"u8.ToArray(), Ints(512), "isomiso2avc1mp41"u8.ToArray());
        var head = type.Length + Movie(0).Length + 8;
        var file = new byte[head + size];
        var made = new MemoryStream(file);
        made.Write(type);
        made.Write(Movie(head));
        made.Write(Ints((int)size + 8));
        made.Write("mdat"u8);
        var (frame, packet) = (0, 0);
        foreach (var (pictures, packets) in chunks)
        {
            foreach (var (data, units, _) in frames.Skip(frame).Take(pictures))
                foreach (var unit in units)
                {
                    made.Write(Ints(unit.End.Value - unit.Start.Value));
                    made.Write(data.AsSpan(unit));
                }
            foreach (var each in sounds.Skip(packet).Take(packets))
                made.Write(each.Data);
            (frame, packet) = (frame + pictures, packet + packets);
        }
        return file;

        // start は、中身の始まる位置。長さは start によらない。
        byte[] Movie(int start)
        {
            var (pictured, sounded, at, first, next) = (new List<int>(), new List<int>(), start, 0, 0);
            foreach (var (pictures, packets) in chunks)
            {
                pictured.Add(at);
                at += frames.Skip(first).Take(pictures).Sum(each => each.Size);
                sounded.Add(at);
                at += sounds.Skip(next).Take(packets).Sum(each => each.Data.Length);
                (first, next) = (first + pictures, next + packets);
            }
            var (width, height, total) = (groups[0].Width, groups[0].Height, At(end, Clock));
            var picture = Box("avc1", new byte[6], Shorts(1), new byte[16], Shorts(width, height), Ints(0x480000, 0x480000, 0), Shorts(1), new byte[32], Shorts(24, -1),
                Box("avcC", [1, sps[1], sps[2], sps[3], 0xFF, 0xE1], Shorts(sps.Length), sps, [1], Shorts(pps.Length), pps, sps[1] == Encoder.High ? [0xFD, 0xF8, 0xF8, 0] : []),
                Box("colr", "nclx"u8.ToArray(), Shorts(1, 1, 1), [0]));  // BT.709、16〜235
            var tone = Box("Opus", new byte[6], Shorts(1), new byte[8], Shorts(2, 16, 0, 0), Ints(SoundBuffer.Rate << 16), Box("dOps", [0, 2], Shorts(Tone.Early), Ints(SoundBuffer.Rate), Shorts(0), [0]));
            int[] heard = [.. sounds.Select(each => At(each.Time, SoundBuffer.Rate)), At(sounds[^1].Time, SoundBuffer.Rate) + SoundBuffer.Rate * Tone.Step / 1000];  // 抜けた所は、前の 1 つを長くして、後ろを詰めない。
            var keys = chunks.Take(chunks.Count - 1).Aggregate(new List<int> { 1 }, (all, each) => [.. all, all[^1] + each.Frames]);
            return Box("moov", Box("mvhd", Ints([0, 0, 0, Clock, total, 0x10000, 0x01000000, 0, 0, .. Matrix, 0, 0, 0, 0, 0, 0, 3])),
                Line(1, "vide", Clock, total, width, height, Box("vmhd", Ints(1, 0, 0)), picture, [.. starts.Zip(starts.Skip(1).Append(total), (one, two) => two - one)],
                    [.. frames.Select(each => each.Size)], [.. chunks.Select(each => each.Frames)], pictured, Box("stss", Ints([0, keys.Count, .. keys]))),
                Line(2, "soun", SoundBuffer.Rate, heard[^1], 0, 0, Box("smhd", Ints(0, 0)), tone, [.. heard.Zip(heard.Skip(1), (one, two) => two - one)],
                    [.. sounds.Select(each => each.Data.Length)], [.. chunks.Select(each => each.Packets)], sounded, []));

            byte[] Line(int id, string kind, int clock, int length, int wide, int high, byte[] about, byte[] entry, int[] lengths, int[] sizes, int[] counts, List<int> places, byte[] more)
            {
                var placed = counts.Zip(places).Where(each => each.First > 0).ToList();  // 最後のまとまりには、音がないことがある。
                return Box("trak", Box("tkhd", Ints([3, 0, 0, id, 0, total, 0, 0, 0, kind == "soun" ? 0x01000000 : 0, .. Matrix, wide << 16, high << 16])),
                    Box("mdia", Box("mdhd", Ints(0, 0, 0, clock, length), Shorts(0x55C4, 0)), Box("hdlr", Ints(0, 0), Encoding.ASCII.GetBytes(kind), Ints(0, 0, 0), [0]),
                        Box("minf", about, Box("dinf", Box("dref", Ints(0, 1), Box("url ", Ints(1)))),
                            Box("stbl", Box("stsd", Ints(0, 1), entry), Runs(lengths), more, Box("stsc", Ints([0, placed.Count, .. placed.SelectMany((each, index) => new[] { index + 1, each.First, 1 })])),
                                Box("stsz", Ints([0, 0, sizes.Length, .. sizes])), Box("stco", Ints([0, placed.Count, .. placed.Select(each => each.Second)]))))));
            }
        }
    }

    /// <summary>1 つずつの長さ。同じ長さの続きは、まとめて書く。</summary>
    static byte[] Runs(int[] lengths)
    {
        var runs = new List<int>();
        foreach (var each in lengths)
            if (runs.Count > 0 && runs[^1] == each)
                runs[^2]++;
            else
                runs.AddRange([1, each]);
        return Box("stts", Ints([0, runs.Count / 2, .. runs]));
    }
}
