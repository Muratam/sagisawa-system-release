namespace ComputerUse.Media;

/// <summary>
/// 届いた音を少しためて、一定の間隔で読めるようにする。48kHz・2 チャンネル。書くのと読むのは、別のスレッドでよい。
/// hold は、ためておく長さ（ミリ秒）。届く間隔の乱れを吸収し、途中で混ぜてはいけないと分かった音を、流す前に捨てる時間にもなる。
/// 書く側と読む側の時計はわずかに違うので、たまり具合を見て、1 回に 1 つだけ多いか少ない標本から作り、音を途切れさせずに合わせる。
/// </summary>
public sealed class SoundBuffer(int hold)
{
    public const int Rate = 48000, Block = Rate / 100;  // 1 回に読む標本の数（10 ミリ秒）。どちらもチャンネルごと

    readonly Lock gate = new();
    readonly float[] ring = new float[Rate * 2];  // 1 秒分
    readonly int target = hold * Rate / 1000 + Block;  // 読む直前の、たまり具合の目安
    long written, read;  // これまでの標本の数
    double level;  // たまり具合のならした値
    bool flowing;

    public void Write(ReadOnlySpan<float> samples)
    {
        lock (gate)
        {
            foreach (var sample in samples[Math.Max(0, samples.Length - ring.Length)..])
                ring[written++ % ring.Length] = sample;
            read = Math.Max(read, written - ring.Length);  // 読まれない間は、古い方から捨てる。
        }
    }

    /// <summary>ためた分を捨てる。</summary>
    public void Clear()
    {
        lock (gate)
            (read, flowing) = (written, false);
    }

    /// <summary>block（Block × 2 個）を埋める。足りなければ無音にして偽を返す。</summary>
    public bool Read(Span<float> block)
    {
        lock (gate)
        {
            var held = (int)(written - read) / 2;
            if (!flowing && held >= target)
                (flowing, level) = (true, target);
            if (!flowing || held <= Block)
            {
                flowing = false;
                block.Clear();
                return false;
            }
            if (held > target + Rate / 10)  // 読んでいない間にたまったか、まとめて届いた。新しい方から続ける。
            {
                read = written - target * 2;
                (held, level) = (target, target);
            }
            level += (held - level) * 0.01;
            var take = Block + (level > target + Block ? 1 : level < target - Block / 2 ? -1 : 0);
            for (var each = 0; each < Block; each++)
            {
                var at = (double)each * take / Block;
                var (first, part) = ((int)at, (float)(at - (int)at));
                for (var side = 0; side < 2; side++)
                {
                    var from = ring[(read + first * 2 + side) % ring.Length];
                    block[each * 2 + side] = from + (ring[(read + first * 2 + 2 + side) % ring.Length] - from) * part;
                }
            }
            read += take * 2;
            return true;
        }
    }
}
