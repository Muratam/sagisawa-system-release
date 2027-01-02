using System.ComponentModel;
using System.Runtime.InteropServices;
using Windows.Win32;
using Windows.Win32.Foundation;
using Windows.Win32.Graphics.Direct3D11;
using Windows.Win32.Graphics.Dxgi;
using Windows.Win32.Graphics.Dxgi.Common;
using Windows.Win32.System.Threading;

namespace ComputerUse.Media;

/// <summary>別の画面のプロセスに渡すテクスチャ。Handles は渡す側のプロセスのハンドルで、枚数分ある。Number は、作り直すたびに増える。</summary>
public sealed record Shared(long Number, long[] Handles);

/// <summary>
/// Child Session の絵を、別の画面のプロセスに GPU の中のまま渡す側。
/// ハンドルは、受け取る側が取りに来る。こちらから相手のプロセスに作ると、番号を知らせる前にこちらが落ちたとき、相手に残る。
/// </summary>
public sealed unsafe class Outgoing(Gpu gpu) : IDisposable
{
    const int Ring = 2;  // 相手が読んでいる 1 枚と、書く 1 枚
    const uint Wait = 20;  // 相手が読み終えるのを待つ時間（ミリ秒）

    readonly List<(Com<ID3D11Texture2D> Texture, Com<IDXGIKeyedMutex> Mutex)> slots = [];
    (uint Width, uint Height) size;
    static long made;

    /// <summary>今渡してあるテクスチャ。大きさが変わると、別の物になる。</summary>
    public Shared? Now { get; private set; }

    /// <summary>Now の中の、最後に写した番号。</summary>
    public int Last { get; private set; }

    /// <summary>写す。相手がまだ読んでいて写せなければ、前の絵のままにする。</summary>
    public void Put(Picture picture)
    {
        var from = (ID3D11Texture2D*)picture.Texture;
        D3D11_TEXTURE2D_DESC about;
        from->GetDesc(&about);
        if (size != (about.Width, about.Height))
            Make(about.Width, about.Height);
        var next = (Last + 1) % Ring;
        if (slots[next].Mutex.P->AcquireSync(0, Wait).Value != 0)  // 時間切れは、成功の番号で返る。
            return;
        gpu.Context.P->CopyResource((ID3D11Resource*)slots[next].Texture.P, (ID3D11Resource*)from);
        gpu.Flush();
        slots[next].Mutex.P->ReleaseSync(0);
        Last = next;
    }

    void Make(uint width, uint height)
    {
        Drop();
        var handles = new long[Ring];
        for (var each = 0; each < Ring; each++)
        {
            var texture = gpu.Texture((int)width, (int)height, DXGI_FORMAT.DXGI_FORMAT_B8G8R8A8_UNORM, D3D11_BIND_FLAG.D3D11_BIND_SHADER_RESOURCE | D3D11_BIND_FLAG.D3D11_BIND_RENDER_TARGET,
                D3D11_RESOURCE_MISC_FLAG.D3D11_RESOURCE_MISC_SHARED_KEYEDMUTEX | D3D11_RESOURCE_MISC_FLAG.D3D11_RESOURCE_MISC_SHARED_NTHANDLE);
            slots.Add((texture, texture.As<IDXGIKeyedMutex>()));
            using var resource = texture.As<IDXGIResource1>();
            HANDLE own;
            resource.P->CreateSharedHandle(null, (uint)(DXGI_SHARED_RESOURCE_RW.DXGI_SHARED_RESOURCE_READ | DXGI_SHARED_RESOURCE_RW.DXGI_SHARED_RESOURCE_WRITE), default, &own);
            handles[each] = (nint)own.Value;
        }
        (size, Now) = ((width, height), new(++made, handles));
    }

    void Drop()
    {
        foreach (var (texture, mutex) in slots)
        {
            mutex.Dispose();
            texture.Dispose();
        }
        slots.Clear();
        foreach (var each in Now?.Handles ?? [])
            PInvoke.CloseHandle(new HANDLE((nint)each));
        (size, Now) = (default, null);
    }

    /// <summary>渡してあるテクスチャを捨てる。続けて Put を呼べば、作り直す。</summary>
    public void Dispose() => Drop();
}

/// <summary>Outgoing から受け取る側。giver は渡す側のプロセス。同じ GPU でなければ開けない。</summary>
public sealed unsafe class Incoming : IDisposable
{
    const uint Wait = 20;  // 相手が書き終えるのを待つ時間（ミリ秒）

    readonly List<(Com<ID3D11Texture2D> Texture, Com<IDXGIKeyedMutex> Mutex)> slots = [];

    public Incoming(Gpu gpu, Shared shared, uint giver)
    {
        using var from = PInvoke.OpenProcess_SafeHandle(PROCESS_ACCESS_RIGHTS.PROCESS_DUP_HANDLE, false, giver);
        using var device = gpu.Device.As<ID3D11Device1>();
        foreach (var each in shared.Handles)
        {
            HANDLE handle;
            if (!PInvoke.DuplicateHandle(new HANDLE(from.DangerousGetHandle()), new HANDLE((nint)each), PInvoke.GetCurrentProcess(), &handle, 0, false, DUPLICATE_HANDLE_OPTIONS.DUPLICATE_SAME_ACCESS))
                throw new Win32Exception(Marshal.GetLastPInvokeError());
            var taken = handle;
            var texture = Com.Make<ID3D11Texture2D>((id, found) => device.P->OpenSharedResource1(taken, id, found));
            PInvoke.CloseHandle(handle);
            slots.Add((texture, texture.As<IDXGIKeyedMutex>()));
        }
    }

    /// <summary>slot を読み始める。読めなければ偽。読めたら、描き終えた後に Done を呼ぶ。</summary>
    public bool Take(int slot) => slots[slot].Mutex.P->AcquireSync(0, Wait).Value == 0;

    /// <summary>slot のテクスチャ。</summary>
    public nint At(int slot) => (nint)slots[slot].Texture.P;

    public void Done(int slot) => slots[slot].Mutex.P->ReleaseSync(0);

    public void Dispose()
    {
        foreach (var (texture, mutex) in slots)
        {
            mutex.Dispose();
            texture.Dispose();
        }
        slots.Clear();
    }
}
