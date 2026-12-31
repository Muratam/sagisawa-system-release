using System.Diagnostics;
using ComputerUse.Media;

namespace ComputerUse;

/// <summary>配信ごとに、音を 1 つに混ぜて渡す。10 ミリ秒ごとに、専用のスレッドで行う。</summary>
sealed class Mixer : IDisposable
{
    /// <summary>混ぜる 1 つの音と、その大きさ。</summary>
    public readonly record struct Voice(SoundBuffer Sound, float Gain);

    const int Late = 10;  // これより多く（回数）遅れたら、取り戻さずに飛ばす。

    readonly Lock gate = new();  // outputs を守る。
    (IOutlet Outlet, Voice[] Voices)[] outputs = [];
    volatile bool ended;
    readonly Alarm alarm = new();
    readonly Thread thread;

    public Mixer()
    {
        thread = new Thread(Run) { IsBackground = true, Priority = ThreadPriority.Highest };
        thread.Start();
    }

    /// <summary>戻った後は、前の分には渡さない。</summary>
    public void Set((IOutlet, Voice[])[] given)
    {
        lock (gate)
            outputs = given;
    }

    void Run()
    {
        var step = Stopwatch.Frequency / 100;
        var due = Stopwatch.GetTimestamp();
        var mixed = new float[SoundBuffer.Block * 2];
        for (; !ended; due += step)
        {
            var now = Stopwatch.GetTimestamp();
            if (due > now)
            {
                alarm.Set(Stopwatch.GetElapsedTime(now, due));
                alarm.WaitOne();
            }
            else if (now - due > step * Late)
                due = now;
            using var one = gate.EnterScope();
            var wanted = outputs.Where(each => each.Outlet.Wanted).ToList();
            var blocks = new Dictionary<SoundBuffer, float[]?>();  // 複数の配信で使う音も、読むのは 1 回
            foreach (var (outlet, voices) in wanted)
            {
                Array.Clear(mixed);
                foreach (var (sound, gain) in voices)
                {
                    if (!blocks.TryGetValue(sound, out var block))
                    {
                        block = new float[mixed.Length];
                        blocks[sound] = block = sound.Read(block) ? block : null;
                    }
                    if (block is not null && gain > 0)
                        for (var each = 0; each < mixed.Length; each++)
                            mixed[each] += block[each] * gain;
                }
                for (var each = 0; each < mixed.Length; each++)
                    mixed[each] = Math.Clamp(mixed[each], -1, 1);
                outlet.Sound(mixed, due);
            }
        }
    }

    public void Dispose()
    {
        ended = true;
        thread.Join();
        alarm.Dispose();
    }
}
