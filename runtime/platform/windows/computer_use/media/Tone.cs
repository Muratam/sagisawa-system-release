using System.Buffers.Binary;
using System.Diagnostics;
using System.Runtime.InteropServices;
using Concentus;

namespace ComputerUse.Media;

/// <summary>履歴の音（Opus）を WAV にする。AI に聴かせるときに記録が大きくなりすぎないように、24kHz・1 チャンネル・16 ビットに落とす。</summary>
static class Tone
{
    public const int Step = 20;  // 履歴の 1 つの長さ（ミリ秒）
    public const int Early = 312;  // Opus のエンコーダーが先読みする標本の数（48kHz）。戻した音は、この分だけ遅れて出る。
    const int Rate = 24000;
    const int Most = Rate * 120 / 1000;  // 1 つのパケットから出る標本の上限

    static int Count(long time) => (int)Math.Round(time * (double)Rate / Stopwatch.Frequency);

    /// <summary>begin から end までの音。左右は混ぜる。届いていない所は無音。begin の前の分は、戻し始めの乱れを捨てるためだけに使う。</summary>
    public static byte[] Wav(IEnumerable<Piece> sounds, long begin, long end)
    {
        const int Head = 44;
        var made = new byte[Head + Count(end - begin) * sizeof(short)];
        void Put(int at, int value) => BinaryPrimitives.WriteInt32LittleEndian(made.AsSpan(at), value);
        "RIFF"u8.CopyTo(made);
        Put(4, made.Length - 8);
        "WAVEfmt "u8.CopyTo(made.AsSpan(8));
        Put(16, 16);
        Put(20, 1 << 16 | 1);  // 圧縮なしの 1 チャンネル
        Put(24, Rate);
        Put(28, Rate * sizeof(short));
        Put(32, 16 << 16 | sizeof(short));
        "data"u8.CopyTo(made.AsSpan(36));
        Put(40, made.Length - Head);
        var samples = MemoryMarshal.Cast<byte, short>(made.AsSpan(Head));
        var opus = OpusCodecFactory.CreateDecoder(Rate, 1);
        var block = new float[Most];
        foreach (var (time, data) in sounds)
        {
            var count = opus.Decode(data, block, Most, false);
            var at = Count(time - begin) - Early * Rate / SoundBuffer.Rate;
            for (var each = Math.Max(0, -at); each < count && at + each < samples.Length; each++)
                samples[at + each] = (short)Math.Clamp(block[each] * 32767, short.MinValue, short.MaxValue);
        }
        return made;
    }
}
