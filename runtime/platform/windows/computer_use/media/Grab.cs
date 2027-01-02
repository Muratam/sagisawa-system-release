using System.Runtime.InteropServices;
using Windows.Graphics;
using Windows.Graphics.Capture;
using Windows.Graphics.DirectX;
using Windows.Win32.Foundation;
using Windows.Win32.Graphics.Direct3D11;
using Windows.Win32.System.WinRT.Direct3D11;
using Windows.Win32.System.WinRT.Graphics.Capture;
using WinRT;

namespace ComputerUse.Media;

/// <summary>
/// 窓を取り続ける。届いた絵は GPU の中のまま持ち、写さずに合成で読む。同じ画面（セッション）の窓だけを取れる。
/// 絵は、変化があったときだけ届く。最小化したり撮影を禁じたりすると、知らせもなく、前の絵が残る。使ってよいかは、使う側が毎回、窓の状態で確かめる。
/// </summary>
public sealed unsafe class Grab : IDisposable
{
    const int Buffers = 3;  // 合成が読んでいる 1 枚と、次に使う最新の 1 枚と、Windows が書く 1 枚
    const DirectXPixelFormat Format = DirectXPixelFormat.B8G8R8A8UIntNormalized;

    readonly Gpu gpu;
    readonly Direct3D11CaptureFramePool pool;
    readonly GraphicsCaptureSession session;
    readonly Lock gate = new();
    SizeInt32 size;
    Direct3D11CaptureFrame? next, shown;
    Com<ID3D11Texture2D>? texture;  // shown の中身
    bool disposed;

    public Grab(Gpu gpu, nint window)
    {
        this.gpu = gpu;
        var item = Item(window);
        size = item.Size;
        pool = Direct3D11CaptureFramePool.CreateFreeThreaded(gpu.Shared, Format, Buffers, size);
        pool.FrameArrived += Arrive;
        session = pool.CreateCaptureSession(item);
        session.IsCursorCaptureEnabled = false;
        session.IsBorderRequired = false;  // ユーザーの画面で、窓の周りに枠を出さない。
        session.StartCapture();
    }

    void Arrive(Direct3D11CaptureFramePool sender, object _)
    {
        lock (gate)
        {
            if (disposed || sender.TryGetNextFrame() is not { } frame)
                return;
            next?.Dispose();
            next = frame;
            if (frame.ContentSize != size && frame.ContentSize is { Width: > 0, Height: > 0 })
            {
                size = frame.ContentSize;
                pool.Recreate(gpu.Shared, Format, Buffers, size);
            }
        }
    }

    /// <summary>今の絵。まだ届いていなければ null。次に呼ぶまで使える。fresh は、前に呼んだときから変わったか。</summary>
    public Picture? Take(out bool fresh)
    {
        lock (gate)
        {
            if (fresh = next is not null)
            {
                Drop();
                (shown, next) = (next, null);
                texture = Inside(shown!);
            }
            if (texture is null)
                return null;
            D3D11_TEXTURE2D_DESC about;
            texture.P->GetDesc(&about);
            var content = shown!.ContentSize;  // 大きくなった直後は、テクスチャより大きい。
            return new((nint)texture.P, Math.Min(content.Width, (int)about.Width), Math.Min(content.Height, (int)about.Height));
        }
    }

    static Com<ID3D11Texture2D> Inside(Direct3D11CaptureFrame frame)
    {
        var surface = MarshalInterface<Windows.Graphics.DirectX.Direct3D11.IDirect3DSurface>.FromManaged(frame.Surface);
        try
        {
            using var access = Com.As<IDirect3DDxgiInterfaceAccess>((void*)surface);
            return Com.Make<ID3D11Texture2D>((id, found) => access.P->GetInterface(id, found));
        }
        finally
        {
            Marshal.Release(surface);
        }
    }

    static GraphicsCaptureItem Item(nint window)
    {
        var id = new Guid("79C3F95B-31F7-4EC2-A464-632EF5D30760");  // IGraphicsCaptureItem
        using var factory = ActivationFactory.Get("Windows.Graphics.Capture.GraphicsCaptureItem");
        using var interop = Com.As<IGraphicsCaptureItemInterop>((void*)factory.ThisPtr);
        void* found;
        interop.P->CreateForWindow((HWND)window, &id, &found);
        try
        {
            return GraphicsCaptureItem.FromAbi((nint)found);
        }
        finally
        {
            Marshal.Release((nint)found);
        }
    }

    void Drop()
    {
        texture?.Dispose();
        texture = null;
        shown?.Dispose();
        shown = null;
    }

    public void Dispose()
    {
        lock (gate)
        {
            disposed = true;
            pool.FrameArrived -= Arrive;  // 残すと、.NET と COM が互いを持ち合い、いつまでも片付かない。
            session.Dispose();
            next?.Dispose();
            Drop();
            pool.Dispose();
        }
    }
}
