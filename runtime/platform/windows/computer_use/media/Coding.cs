using Windows.Win32.Graphics.Direct3D11;
using Windows.Win32.Graphics.Dxgi.Common;

namespace ComputerUse.Media;

/// <summary>
/// 1 つの大きさ・fps・GPU でエンコードを続ける。どれかが変わったら、作り直す。エンコーダーを作るのには時間がかかるので、専用のスレッドで行い、どの呼び出しもすぐに戻る。
/// 使えるエンコーダーを順に試し、途中で動かなくなったら次に替える。
/// </summary>
sealed unsafe class Coding : IDisposable
{
    const int Ring = 6;  // 合成が書く 1 枚と、エンコーダーが同時に持つ分

    readonly Gpu gpu;
    readonly int width, height, fps;
    readonly Encoder.Made made;
    readonly Action begun, failed;
    readonly Lock gate = new();
    readonly AutoResetEvent signal = new(false);
    readonly Com<ID3D11Texture2D>[] slots = new Com<ID3D11Texture2D>[Ring];
    int last;  // 最後に写した 1 枚
    long time;  // その時刻。渡し終えたら 0
    bool key, ended;

    /// <summary>begun は、エンコーダーを作るたびに、最初の 1 枚の前に呼ぶ。failed は、使えるエンコーダーがなくなったときに呼ぶ。</summary>
    public Coding(Gpu gpu, int width, int height, int fps, Encoder.Made made, Action begun, Action failed)
    {
        (this.gpu, this.width, this.height, this.fps, this.made, this.begun, this.failed) = (gpu, width, height, fps, made, begun, failed);
        for (var each = 0; each < Ring; each++)
            slots[each] = gpu.Texture(width, height, DXGI_FORMAT.DXGI_FORMAT_NV12, D3D11_BIND_FLAG.D3D11_BIND_RENDER_TARGET);
        new Thread(Run) { IsBackground = true, Priority = ThreadPriority.AboveNormal }.Start();
    }

    /// <summary>1 枚を写して頼む。前の 1 枚がまだ始まっていなければ、それは飛ばす。key なら、キーフレームにする。</summary>
    public void Put(nint nv12, long at, bool wanted)
    {
        lock (gate)
        {
            if (ended)
                return;
            if (time == 0)
                last = (last + 1) % Ring;
            gpu.Context.P->CopyResource((ID3D11Resource*)slots[last].P, (ID3D11Resource*)nv12);
            (time, key) = (at, key || wanted);
        }
        signal.Set();
    }

    void Run()
    {
        try
        {
            foreach (var kind in Encoder.Kinds(gpu))
            {
                try
                {
                    using var encoder = new Encoder(gpu, kind, width, height, fps, made);
                    Log.Say($"{width}×{height}・{fps}fps を {kind.Name} でエンコードする{(kind.Luid == gpu.Luid ? "" : kind.Luid is null ? "（CPU）" : "（合成とは別の GPU）")}");
                    begun();
                    if (Feed(encoder))
                        return;
                }
                catch (Exception error)  // 理由の番号ごとに違う例外になる。
                {
                    if (gpu.Lost)
                        return;  // 合成のスレッドが気づき、新しい GPU で作り直す。
                    Log.Say($"{kind.Name} を使えない（{error.Message}）");
                }
            }
            failed();
        }
        finally
        {
            lock (gate)
            {
                ended = true;
                foreach (var each in slots)
                    each.Dispose();
            }
        }
    }

    /// <summary>終わるまで続ける。</summary>
    bool Feed(Encoder encoder)
    {
        while (true)
        {
            signal.WaitOne();
            int slot;
            long at;
            bool wanted;
            lock (gate)
            {
                if (ended)
                    return true;
                if (time == 0)
                    continue;
                (slot, at, wanted, time, key) = (last, time, key, 0, false);
            }
            encoder.Put(slots[slot], at, wanted);
        }
    }

    public void Dispose()
    {
        lock (gate)
            ended = true;
        signal.Set();
    }
}