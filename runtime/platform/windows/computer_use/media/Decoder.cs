using System.Collections.Concurrent;
using Windows.Win32;
using Windows.Win32.Foundation;
using Windows.Win32.Graphics.Direct3D11;
using Windows.Win32.Graphics.Dxgi.Common;
using Windows.Win32.Media.MediaFoundation;
using Windows.Win32.System.Com;

namespace ComputerUse.Media;

/// <summary>H.264 のデコード。Windows 標準のデコーダーに GPU を渡し、NV12 のテクスチャのまま受け取る。</summary>
sealed unsafe class Decoder : IDisposable
{
    /// <summary>texture の slice 枚目の、area の範囲だけが絵。戻った後は使えない。</summary>
    public delegate void Shown(ID3D11Texture2D* texture, uint slice, RECT area);

    /// <summary>次の 1 枚の始まりの印（AUD）。流れによっては、次が届くまで今の 1 枚を出さず、1 フレーム遅れるので、後ろに足して、ここで終わりだと伝える。</summary>
    static readonly byte[] End = [0, 0, 0, 1, 9, 0x30];

    readonly Com<IMFTransform> transform;
    readonly Shown shown;
    RECT area;

    public Decoder(Gpu gpu, Shown shown)
    {
        this.shown = shown;
        transform = Com.Make<IMFTransform>((id, found) =>
        {
            var kind = new Guid("62CE7E72-4C71-4D20-B15D-452831A87D9D");  // CLSID_MSH264DecoderMFT
            PInvoke.CoCreateInstance(&kind, null, CLSCTX.CLSCTX_INPROC_SERVER, id, found).ThrowOnFailure();
        });
        IMFAttributes* about;
        transform.P->GetAttributes(&about);
        using (var held = new Com<IMFAttributes>(about))
            Mf.Set(about, PInvoke.MF_LOW_LATENCY, 1u);
        Mf.Use(transform, gpu);
        using (var input = Mf.Video(PInvoke.MFVideoFormat_H264))
            transform.P->SetInputType(0, input, 0);
        Choose();
        Mf.Begin(transform);
    }

    /// <summary>NV12 で出させる。大きさは、流れの中で変わる。</summary>
    void Choose()
    {
        for (var each = 0u; ; each++)
        {
            IMFMediaType* found;
            transform.P->GetOutputAvailableType(0, each, &found).ThrowOnFailure();
            using var type = new Com<IMFMediaType>(found);
            var name = PInvoke.MF_MT_SUBTYPE;
            Guid format;
            found->GetGUID(&name, &format);
            if (format != PInvoke.MFVideoFormat_NV12)
                continue;
            transform.P->SetOutputType(0, found, 0);
            name = PInvoke.MF_MT_MINIMUM_DISPLAY_APERTURE;  // 1080 の絵は、16 の倍数の 1088 で届く。
            MFVideoArea part;
            if (((IMFAttributes*)found)->GetBlob(&name, (byte*)&part, (uint)sizeof(MFVideoArea), null).Succeeded)
                area = new() { left = part.OffsetX.value, top = part.OffsetY.value, right = part.OffsetX.value + part.Area.cx, bottom = part.OffsetY.value + part.Area.cy };
            else
            {
                name = PInvoke.MF_MT_FRAME_SIZE;
                ulong size;
                area = ((IMFAttributes*)found)->GetUINT64(&name, &size).Succeeded ? new() { right = (int)(size >> 32), bottom = (int)(uint)size } : default;
            }
            return;
        }
    }

    public void Put(byte[] frame)
    {
        using (var buffer = Mf.Memory(frame.Length + End.Length, room =>
        {
            frame.CopyTo(new Span<byte>(room, frame.Length));
            End.CopyTo(new Span<byte>(room + frame.Length, End.Length));
        }))
            Mf.Give(transform, buffer, 0, 0).ThrowOnFailure();
        while (Mf.Take(transform, 0, Choose) is { } sample)
            using (sample)
            {
                IMFMediaBuffer* found;
                sample.P->GetBufferByIndex(0, &found);
                using var buffer = new Com<IMFMediaBuffer>(found);
                using var held = buffer.As<IMFDXGIBuffer>();
                using var texture = Com.Make<ID3D11Texture2D>((id, made) => held.P->GetResource(id, made));
                uint slice;
                held.P->GetSubresourceIndex(&slice);
                shown(texture, slice, area);
            }
    }

    public void Dispose()
    {
        transform.P->ProcessMessage(MFT_MESSAGE_TYPE.MFT_MESSAGE_SET_D3D_MANAGER, 0);
        transform.Dispose();
    }
}

/// <summary>1 つの GPU でデコードを続け、最新の絵を BGRA で持つ。GPU が変わったら、作り直す。専用のスレッドで行うので、どの呼び出しもすぐに戻る。Take と Dispose は、合成のスレッドから呼ぶ。</summary>
sealed unsafe class Decoding : IDisposable
{
    const int Queue = 60;  // デコードを待つ枚数の上限

    /// <summary>絵を置く 1 枚。写す部品は、大きさごとに作り直す。</summary>
    sealed class Slot(Gpu gpu, int width, int height) : IDisposable
    {
        public readonly int Width = width, Height = height;
        public readonly Com<ID3D11Texture2D> Texture = gpu.Texture(width, height, DXGI_FORMAT.DXGI_FORMAT_B8G8R8A8_UNORM, D3D11_BIND_FLAG.D3D11_BIND_RENDER_TARGET | D3D11_BIND_FLAG.D3D11_BIND_SHADER_RESOURCE);
        public void Dispose() => Texture.Dispose();
    }

    readonly Gpu gpu;
    readonly Action fresh, broken;
    readonly BlockingCollection<byte[]> frames = new(Queue);
    readonly Lock gate = new();
    readonly Slot?[] slots = new Slot?[3];  // 合成が読んでいる 1 枚、最新の 1 枚、書いている 1 枚
    int shown = 0, ready = 1, writing = 2;
    bool news, ended, finished;  // ended は Dispose した、finished はスレッドが終わった。
    (int Width, int Height) size;
    Com<ID3D11VideoProcessorEnumerator>? kinds;
    Com<ID3D11VideoProcessor>? processor;

    /// <summary>fresh は新しい絵ができたとき、broken は次のキーフレームまで続けられなくなったときに呼ぶ。</summary>
    public Decoding(Gpu gpu, Action fresh, Action broken)
    {
        (this.gpu, this.fresh, this.broken) = (gpu, fresh, broken);
        new Thread(Run) { IsBackground = true, Priority = ThreadPriority.AboveNormal }.Start();
    }

    /// <summary>順に渡す。間に合わなければ捨てる。</summary>
    public void Put(byte[] frame)
    {
        lock (gate)
            if (ended || frames.TryAdd(frame))
                return;
        broken();
    }

    /// <summary>最新の絵。次に呼ぶまで、書き換えずに残す。</summary>
    public Picture? Take()
    {
        lock (gate)
        {
            if (news)
                (shown, ready, news) = (ready, shown, false);
            return slots[shown] is { } slot ? new((nint)slot.Texture.P, slot.Width, slot.Height) : null;
        }
    }

    void Run()
    {
        Decoder? decoder = null;
        foreach (var frame in frames.GetConsumingEnumerable())
        {
            if (frames.IsAddingCompleted)
                break;
            try
            {
                decoder ??= new(gpu, Show);
                decoder.Put(frame);
            }
            catch (Exception error)  // 理由の番号ごとに違う例外になる。
            {
                decoder?.Dispose();
                decoder = null;
                if (gpu.Lost)
                    break;  // 合成のスレッドが気づき、新しい GPU で作り直す。
                Log.Say($"タブの映像を読めないので、キーフレームからやり直す（{error.Message}）");
                broken();
            }
        }
        decoder?.Dispose();
        processor?.Dispose();
        kinds?.Dispose();
        lock (gate)
        {
            finished = true;
            Release();
        }
    }

    /// <summary>絵は、合成が使わなくなり（Dispose）、スレッドも終わってから離す。GPU が失われると、スレッドが先に終わる。</summary>
    void Release()
    {
        if (ended && finished)
            foreach (var each in slots)
                each?.Dispose();
    }

    void Show(ID3D11Texture2D* texture, uint slice, RECT area)
    {
        var (width, height) = (area.right - area.left, area.bottom - area.top);
        using var films = gpu.Device.As<ID3D11VideoDevice>();
        using var video = gpu.Context.As<ID3D11VideoContext1>();
        if (size != (width, height))
            Prepare(films, video, width, height);
        if (slots[writing] is not { } slot || (slot.Width, slot.Height) != size)
        {
            slots[writing]?.Dispose();
            slots[writing] = slot = new(gpu, width, height);
        }
        var from = new D3D11_VIDEO_PROCESSOR_INPUT_VIEW_DESC { ViewDimension = D3D11_VPIV_DIMENSION.D3D11_VPIV_DIMENSION_TEXTURE2D };
        from.Anonymous.Texture2D.ArraySlice = slice;
        ID3D11VideoProcessorInputView* before;
        films.P->CreateVideoProcessorInputView((ID3D11Resource*)texture, kinds!, &from, &before);
        using var input = new Com<ID3D11VideoProcessorInputView>(before);
        var into = new D3D11_VIDEO_PROCESSOR_OUTPUT_VIEW_DESC { ViewDimension = D3D11_VPOV_DIMENSION.D3D11_VPOV_DIMENSION_TEXTURE2D };
        ID3D11VideoProcessorOutputView* after;
        films.P->CreateVideoProcessorOutputView((ID3D11Resource*)slot.Texture.P, kinds!, &into, &after);
        using var output = new Com<ID3D11VideoProcessorOutputView>(after);
        video.P->VideoProcessorSetStreamSourceRect(processor!, 0, true, &area);
        var stream = new D3D11_VIDEO_PROCESSOR_STREAM { Enable = true, pInputSurface = input };
        video.P->VideoProcessorBlt(processor!, output, 0, 1, &stream);
        lock (gate)
            (ready, writing, news) = (writing, ready, true);
        fresh();
    }

    void Prepare(ID3D11VideoDevice* films, ID3D11VideoContext1* video, int width, int height)
    {
        processor?.Dispose();
        kinds?.Dispose();
        var rate = new DXGI_RATIONAL { Numerator = 30, Denominator = 1 };  // 色の変換だけに使うので、実際の fps でなくてよい。
        var content = new D3D11_VIDEO_PROCESSOR_CONTENT_DESC
        {
            InputFrameFormat = D3D11_VIDEO_FRAME_FORMAT.D3D11_VIDEO_FRAME_FORMAT_PROGRESSIVE, InputFrameRate = rate, OutputFrameRate = rate, InputWidth = (uint)width, InputHeight = (uint)height,
            OutputWidth = (uint)width, OutputHeight = (uint)height, Usage = D3D11_VIDEO_USAGE.D3D11_VIDEO_USAGE_OPTIMAL_SPEED,
        };
        ID3D11VideoProcessorEnumerator* found;
        films->CreateVideoProcessorEnumerator(&content, &found);
        kinds = new(found);
        ID3D11VideoProcessor* made;
        films->CreateVideoProcessor(found, 0, &made);
        processor = new(made);
        video->VideoProcessorSetStreamColorSpace1(made, 0, DXGI_COLOR_SPACE_TYPE.DXGI_COLOR_SPACE_YCBCR_STUDIO_G22_LEFT_P709);
        video->VideoProcessorSetOutputColorSpace1(made, DXGI_COLOR_SPACE_TYPE.DXGI_COLOR_SPACE_RGB_FULL_G22_NONE_P709);
        video->VideoProcessorSetStreamAutoProcessingMode(made, 0, false);  // GPU の設定による画質の補正をかけさせない。
        size = (width, height);
    }

    public void Dispose()
    {
        lock (gate)
        {
            if (ended)
                return;
            ended = true;
            frames.CompleteAdding();
            Release();
        }
    }
}