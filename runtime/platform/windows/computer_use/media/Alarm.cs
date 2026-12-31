using Microsoft.Win32.SafeHandles;
using Windows.Win32;
using Windows.Win32.Foundation;

namespace ComputerUse.Media;

/// <summary>決まった時刻に起きる、精度の高い目覚まし。ほかの合図と一緒に待てる。</summary>
public sealed unsafe class Alarm : WaitHandle
{
    const uint All = 0x1F0003;  // TIMER_ALL_ACCESS

    public Alarm() => SafeWaitHandle = new SafeWaitHandle((nint)PInvoke.CreateWaitableTimerEx(null, default(PCWSTR), PInvoke.CREATE_WAITABLE_TIMER_HIGH_RESOLUTION, All).Value, ownsHandle: true);

    /// <summary>after の後に 1 回だけ起こす。前の分は取り消す。</summary>
    public void Set(TimeSpan after)
    {
        var due = -Math.Max(1, after.Ticks);  // 負なら、今からの長さ
        PInvoke.SetWaitableTimer(new HANDLE(SafeWaitHandle.DangerousGetHandle()), &due, 0, null, null, false);
    }
}
