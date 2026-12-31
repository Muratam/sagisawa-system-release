using System.Diagnostics;
using Concentus;
using Concentus.Enums;

namespace ComputerUse.Media;

/// <summary>届いた Opus を、48kHz・2 チャンネルの音に戻してためる。</summary>
sealed class Hearing(SoundBuffer sound)
{
    const int Most = 5760;  // 1 つのパケットに入る標本の上限（120 ミリ秒）
    const int Usual = SoundBuffer.Rate / 50;  // Chrome は 20 ミリ秒ごとに送る。
    const int Fill = 5;  // 欠けた分を、前後から作った音で埋める数の上限

    readonly IOpusDecoder opus = OpusCodecFactory.CreateDecoder(SoundBuffer.Rate, 2);
    readonly float[] samples = new float[Most * 2];

    public void Add(ReadOnlySpan<byte> packet, int lost)
    {
        for (var each = 0; each < Math.Min(lost, Fill); each++)
            sound.Write(samples.AsSpan(0, opus.Decode([], samples, Usual, false) * 2));
        try
        {
            sound.Write(samples.AsSpan(0, opus.Decode(packet, samples, Most, false) * 2));
        }
        catch (OpusException) { }  // 壊れた 1 つは飛ばす。
    }
}

/// <summary>10 ミリ秒ごとの音を、20 ミリ秒ごとの Opus にする。</summary>
sealed class Speaking
{
    const int Rate = 128_000;  // 1 秒あたりのビット数
    const int Size = SoundBuffer.Block * 2;  // 1 つにまとめる標本の数

    readonly IOpusEncoder opus = OpusCodecFactory.CreateEncoder(SoundBuffer.Rate, 2, OpusApplication.OPUS_APPLICATION_AUDIO);
    readonly float[] samples = new float[Size * 2];
    readonly byte[] packet = new byte[1275];
    long began;  // 半分たまっている分の時刻。なければ 0

    public Speaking() => (opus.Bitrate, opus.Complexity) = (Rate, 5);

    /// <summary>1 つできたら返す。time は、その始めの時刻</summary>
    public ReadOnlySpan<byte> Add(ReadOnlySpan<float> block, ref long time)
    {
        if (began == 0 || time - began > Stopwatch.Frequency / 50)  // 視聴者がいなかった間の残りは使わない。
        {
            block.CopyTo(samples);
            began = time;
            return [];
        }
        block.CopyTo(samples.AsSpan(block.Length));
        (time, began) = (began, 0);
        return packet.AsSpan(0, opus.Encode(samples, Size, packet, packet.Length));
    }
}