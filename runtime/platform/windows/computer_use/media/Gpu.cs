using System.Runtime.InteropServices;
using Windows.Graphics.DirectX.Direct3D11;
using Windows.Win32;
using Windows.Win32.Foundation;
using Windows.Win32.Graphics.Direct3D;
using Windows.Win32.Graphics.Direct3D11;
using Windows.Win32.Graphics.Dxgi;
using Windows.Win32.Graphics.Dxgi.Common;
using Windows.Win32.System.Com;
using WinRT;

namespace ComputerUse.Media;

/// <summary>
/// Direct3D 11 のデバイス。どのスレッドからも使える。ただし、描画の設定（OMSet… など）を変えてよいのは、合成のスレッドが使う Canvas.cs だけ。ほかは、写すか VideoProcessorBlt だけにする。
/// GPU が失われる（ドライバーの更新など）と、これから作った物はどれも使えなくなる。合成のスレッドが気づき、作り直して配り直す（Edge.cs の Use）。
/// </summary>
public sealed unsafe class Gpu : IDisposable
{
    internal readonly Com<ID3D11Device> Device;
    internal readonly Com<ID3D11DeviceContext> Context;
    internal readonly IDirect3DDevice Shared;  // Windows.Graphics.Capture に渡す形

    /// <summary>この PC の中での GPU の番号。別の画面のプロセスに、同じ GPU を使わせるときに渡す。PC の起動ごとに変わる。</summary>
    public long Luid { get; }

    /// <summary>luid がなければ、主なディスプレイのつながる GPU を使う。</summary>
    public Gpu(long? luid = null)
    {
        using var chosen = luid is { } wanted ? Find(wanted) : null;
        ID3D11Device* device;
        ID3D11DeviceContext* context;
        PInvoke.D3D11CreateDevice(chosen is null ? null : chosen.P, chosen is null ? D3D_DRIVER_TYPE.D3D_DRIVER_TYPE_HARDWARE : D3D_DRIVER_TYPE.D3D_DRIVER_TYPE_UNKNOWN, HMODULE.Null,
            D3D11_CREATE_DEVICE_FLAG.D3D11_CREATE_DEVICE_BGRA_SUPPORT | D3D11_CREATE_DEVICE_FLAG.D3D11_CREATE_DEVICE_VIDEO_SUPPORT, null, 0, PInvoke.D3D11_SDK_VERSION, &device, null, &context).ThrowOnFailure();
        (Device, Context) = (new(device), new(context));
        using (var guard = Context.As<ID3D11Multithread>())
            guard.P->SetMultithreadProtected(true);
        using var dxgi = Device.As<IDXGIDevice>();
        IDXGIAdapter* found;
        dxgi.P->GetAdapter(&found);
        using (var adapter = new Com<IDXGIAdapter>(found))
        {
            var id = adapter.P->GetDesc().AdapterLuid;
            Luid = (long)id.HighPart << 32 | id.LowPart;
        }
        Windows.Win32.System.WinRT.IInspectable* made;
        PInvoke.CreateDirect3D11DeviceFromDXGIDevice(dxgi, &made).ThrowOnFailure();
        Shared = MarshalInterface<IDirect3DDevice>.FromAbi((nint)made);
        ((IUnknown*)made)->Release();
    }

    /// <summary>もう使えない。作り直すしかない。</summary>
    public bool Lost
    {
        get
        {
            try
            {
                Device.P->GetDeviceRemovedReason();
                return false;
            }
            catch (Exception)  // 理由の番号ごとに違う例外になる。
            {
                return true;
            }
        }
    }

    /// <summary>作り直す前に呼ぶ。窓の取得の部品は、.NET が片付けるまで、失われた GPU を持ち続ける。</summary>
    public static void Collect()
    {
        GC.Collect();
        GC.WaitForPendingFinalizers();
    }

    /// <summary>この PC の GPU の番号</summary>
    public static List<long> All()
    {
        using var factory = Com.Make<IDXGIFactory4>((id, found) => PInvoke.CreateDXGIFactory2(0, id, found).ThrowOnFailure());
        var all = new List<long>();
        IDXGIAdapter* found;
        while (factory.P->EnumAdapters((uint)all.Count, &found).Succeeded)
        {
            using var adapter = new Com<IDXGIAdapter>(found);
            var id = found->GetDesc().AdapterLuid;
            all.Add((long)id.HighPart << 32 | id.LowPart);
        }
        return all;
    }

    static Com<IDXGIAdapter> Find(long luid)
    {
        using var factory = Com.Make<IDXGIFactory4>((id, found) => PInvoke.CreateDXGIFactory2(0, id, found).ThrowOnFailure());
        return Com.Make<IDXGIAdapter>((id, found) => factory.P->EnumAdapterByLuid(new LUID { HighPart = (int)(luid >> 32), LowPart = (uint)luid }, id, found));
    }

    internal Com<ID3D11Texture2D> Texture(int width, int height, DXGI_FORMAT format, D3D11_BIND_FLAG bind, D3D11_RESOURCE_MISC_FLAG misc = 0, bool read = false)
    {
        var about = new D3D11_TEXTURE2D_DESC
        {
            Width = (uint)width, Height = (uint)height, MipLevels = 1, ArraySize = 1, Format = format, SampleDesc = new() { Count = 1 }, BindFlags = bind, MiscFlags = misc,
            Usage = read ? D3D11_USAGE.D3D11_USAGE_STAGING : D3D11_USAGE.D3D11_USAGE_DEFAULT, CPUAccessFlags = read ? D3D11_CPU_ACCESS_FLAG.D3D11_CPU_ACCESS_READ : 0,
        };
        ID3D11Texture2D* made;
        Device.P->CreateTexture2D(&about, null, &made);
        return new(made);
    }

    /// <summary>B8G8R8A8 の絵を読む。1 画素は B・G・R・A の 4 バイトで、行の間に隙間はない。</summary>
    internal byte[] Read(ID3D11Texture2D* picture, int width, int height)
    {
        using var staging = Texture(width, height, DXGI_FORMAT.DXGI_FORMAT_B8G8R8A8_UNORM, 0, read: true);
        Context.P->CopyResource((ID3D11Resource*)staging.P, (ID3D11Resource*)picture);
        D3D11_MAPPED_SUBRESOURCE seen;
        Context.P->Map((ID3D11Resource*)staging.P, 0, D3D11_MAP.D3D11_MAP_READ, 0, &seen);
        var data = new byte[width * height * 4];
        for (var row = 0; row < height; row++)
            Marshal.Copy((nint)seen.pData + row * (nint)seen.RowPitch, data, row * width * 4, width * 4);
        Context.P->Unmap((ID3D11Resource*)staging.P, 0);
        return data;
    }

    /// <summary>頼んだ処理を、ほかのプロセスやエンコードの前に始めさせる。</summary>
    public void Flush() => Context.P->Flush();

    public void Dispose()
    {
        (Shared as IDisposable)?.Dispose();
        Context.Dispose();
        Device.Dispose();
    }
}
