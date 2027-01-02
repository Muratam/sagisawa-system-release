using System.Runtime.InteropServices;
using Windows.Win32;
using Windows.Win32.Foundation;
using Windows.Win32.Graphics.Direct3D11;
using Windows.Win32.Graphics.Dxgi.Common;
using Windows.Win32.Media.MediaFoundation;
using Windows.Win32.System.Com;

namespace ComputerUse.Media;

/// <summary>H.264 のエンコード。Media Foundation の、GPU のもの（非同期）と、標準の CPU のもの（同期）を、同じ形で使う。</summary>
sealed unsafe class Encoder : IDisposable
{
    /// <summary>使えるエンコーダー。Luid は GPU の番号で、CPU で行うものは null。合成と違う GPU か CPU なら、いったん CPU のメモリに写して渡す。</summary>
    public sealed record Kind(string Name, long? Luid);

    public delegate void Made(ReadOnlySpan<byte> data, long time, bool key);

    const uint Rate = 6_000_000;  // 1 秒あたりのビット数。全員に同じものを配るので、回線の細い視聴者がいても変えない。
    const int Hung = 2000;  // 渡した絵を受け取らないまま、これだけたてば（ミリ秒）、動いていないとみなす。
    public const int High = 100;  // eAVEncH264VProfile_High
    const uint NeedInput = 601, HaveOutput = 602;  // METransformNeedInput・METransformHaveOutput

    readonly Gpu gpu;
    readonly int width, height, fps;
    readonly Kind kind;
    readonly Made made;
    Com<IMFActivate> activate = null!;
    Com<IMFTransform> transform = null!;
    Com<ICodecAPI> settings = null!;
    Com<IMFMediaEventGenerator>? events;
    Com<ID3D11Texture2D>? staging;  // CPU のメモリに写すときだけ使う。
    Gpu? other;  // 合成と違う GPU
    Thread? listener;
    readonly SemaphoreSlim room = new(0);
    volatile Exception? broken;

    static List<(string Name, Com<IMFActivate> Activate)> Find(long? luid)
    {
        using var limits = Limits(luid);
        var flags = luid is null ? MFT_ENUM_FLAG.MFT_ENUM_FLAG_SYNCMFT : MFT_ENUM_FLAG.MFT_ENUM_FLAG_HARDWARE;
        var from = new MFT_REGISTER_TYPE_INFO { guidMajorType = PInvoke.MFMediaType_Video, guidSubtype = PInvoke.MFVideoFormat_NV12 };
        var to = new MFT_REGISTER_TYPE_INFO { guidMajorType = PInvoke.MFMediaType_Video, guidSubtype = PInvoke.MFVideoFormat_H264 };
        IMFActivate** list;
        uint count;
        PInvoke.MFTEnum2(PInvoke.MFT_CATEGORY_VIDEO_ENCODER, flags | MFT_ENUM_FLAG.MFT_ENUM_FLAG_SORTANDFILTER, &from, &to, limits is null ? null : limits.P, &list, &count).ThrowOnFailure();
        var found = new List<(string, Com<IMFActivate>)>();
        for (var each = 0; each < count; each++)
        {
            var name = PInvoke.MFT_FRIENDLY_NAME_Attribute;
            PWSTR text;
            uint length;
            list[each]->GetAllocatedString(&name, &text, &length);
            found.Add((text.ToString(), new(list[each])));
            PInvoke.CoTaskMemFree(text.Value);
        }
        PInvoke.CoTaskMemFree(list);
        return found;
    }

    static Com<IMFAttributes>? Limits(long? luid)
    {
        if (luid is not { } wanted)
            return null;
        IMFAttributes* made;
        PInvoke.MFCreateAttributes(&made, 1).ThrowOnFailure();
        var name = PInvoke.MFT_ENUM_ADAPTER_LUID;
        made->SetBlob(&name, (byte*)&wanted, sizeof(long));
        return new(made);
    }

    /// <summary>使う順。合成と同じ GPU、ほかの GPU（GeForce、Radeon の順）、CPU</summary>
    public static List<Kind> Kinds(Gpu gpu)
    {
        var found = new List<Kind>();
        foreach (var luid in Gpu.All().OrderBy(each => each == gpu.Luid ? 0 : 1).Select(each => (long?)each).Append(null))
            foreach (var (name, activate) in Find(luid))
            {
                activate.Dispose();
                found.Add(new(name, luid));
            }
        // 同じ GPU が、番号を変えて 2 回載ることがある。
        return [.. found.DistinctBy(each => each.Name).OrderBy(each => each.Luid == gpu.Luid ? 0 : each.Luid is null ? 3 : each.Name.StartsWith("NVIDIA") ? 1 : 2)];
    }

    /// <summary>made には、できた 1 枚を渡す。time は、Put に渡したもの</summary>
    public Encoder(Gpu gpu, Kind kind, int width, int height, int fps, Made made)
    {
        (this.gpu, this.kind, this.width, this.height, this.fps, this.made) = (gpu, kind, width, height, fps, made);
        try
        {
            Open();
        }
        catch (Exception)
        {
            Dispose();
            throw;
        }
    }

    void Open()
    {
        var found = Find(kind.Luid);
        activate = found.First(each => each.Name == kind.Name).Activate;
        foreach (var (_, unused) in found.Where(each => each.Activate != activate))
            unused.Dispose();
        transform = Com.Make<IMFTransform>((id, one) => *one = activate.P->ActivateObject(id));
        if (Hardware)
        {
            IMFAttributes* about;
            transform.P->GetAttributes(&about);
            using var held = new Com<IMFAttributes>(about);
            Mf.Set(about, PInvoke.MF_TRANSFORM_ASYNC_UNLOCK, 1u);
            Mf.Set(about, PInvoke.MF_LOW_LATENCY, 1u);
        }
        if (kind.Luid is { } luid)
            Mf.Use(transform, Near ? gpu : other = new(luid));
        if (!Near)
            staging = gpu.Texture(width, height, DXGI_FORMAT.DXGI_FORMAT_NV12, 0, read: true);
        settings = transform.As<ICodecAPI>();
        Set(typeof(CODECAPI_AVEncCommonRateControlMode).GUID, (uint)eAVEncCommonRateControlMode.eAVEncCommonRateControlMode_CBR);
        Set(typeof(CODECAPI_AVEncCommonMeanBitRate).GUID, Rate);
        Set(typeof(CODECAPI_AVLowLatencyMode).GUID, 1, flag: true);
        Sparse();
        using (var output = Type(PInvoke.MFVideoFormat_H264))
        {
            Mf.Set(output, PInvoke.MF_MT_AVG_BITRATE, Rate);
            Mf.Set(output, PInvoke.MF_MT_MPEG2_PROFILE, (uint)High);
            transform.P->SetOutputType(0, output, 0);
        }
        using (var input = Type(PInvoke.MFVideoFormat_NV12))
            transform.P->SetInputType(0, input, 0);
        Sparse();
        Mf.Begin(transform);
        if (!Hardware)
            return;
        events = transform.As<IMFMediaEventGenerator>();
        listener = new Thread(Listen) { IsBackground = true, Priority = ThreadPriority.AboveNormal };
        listener.Start();
    }

    /// <summary>キーフレームは、求めたときだけ作らせる。前後の両方を参照する絵（B）は、遅れるので使わない。形を決める前と後の、どちらでだけ受けるかが、エンコーダーによって違う。</summary>
    void Sparse()
    {
        Set(typeof(CODECAPI_AVEncMPVGOPSize).GUID, (uint)fps * 3600);
        Set(typeof(CODECAPI_AVEncMPVDefaultBPictureCount).GUID, 0);
    }

    /// <summary>対応していない設定は、飛ばす。</summary>
    void Set(Guid name, uint value, bool flag = false)
    {
        const ushort Number = 19, Bool = 11;  // VT_UI4・VT_BOOL
        var given = stackalloc long[3];  // VARIANT
        (*(ushort*)given, given[1]) = (flag ? Bool : Number, flag ? 0xFFFF : value);
        settings.P->SetValue(&name, (Windows.Win32.System.Variant.VARIANT*)given);
    }

    Com<IMFMediaType> Type(Guid format)
    {
        var made = Mf.Video(format);
        Mf.Set(made, PInvoke.MF_MT_FRAME_SIZE, Mf.Pair(width, height));
        Mf.Set(made, PInvoke.MF_MT_FRAME_RATE, Mf.Pair(fps, 1));
        Mf.Set(made, PInvoke.MF_MT_PIXEL_ASPECT_RATIO, Mf.Pair(1, 1));
        Mf.Set(made, PInvoke.MF_MT_INTERLACE_MODE, (uint)MFVideoInterlaceMode.MFVideoInterlace_Progressive);
        Mf.Set(made, PInvoke.MF_MT_YUV_MATRIX, Mf.Standard);
        Mf.Set(made, PInvoke.MF_MT_VIDEO_NOMINAL_RANGE, Mf.Narrow);
        return made;
    }

    /// <summary>1 枚を渡す。受け取れるようになるまで待つ。picture は、できるまで書き換えない。</summary>
    public void Put(ID3D11Texture2D* picture, long time, bool key)
    {
        if (Hardware && !room.Wait(Hung))
            throw new TimeoutException($"{kind.Name} が受け取らない");
        if (broken is { } why)
            throw new InvalidOperationException(why.Message, why);
        if (key)
            Set(typeof(CODECAPI_AVEncVideoForceKeyFrame).GUID, 1);
        using var buffer = Near ? Film(picture) : Read(picture);
        Mf.Give(transform, buffer, time, TimeSpan.TicksPerSecond / fps).ThrowOnFailure();
        if (!Hardware)
            Take();
    }

    bool Hardware => kind.Luid is not null;
    bool Near => kind.Luid == gpu.Luid;
    int Size => width * height * 3 / 2;

    Com<IMFMediaBuffer> Film(ID3D11Texture2D* picture)
    {
        var id = typeof(ID3D11Texture2D).GUID;
        IMFMediaBuffer* made;
        PInvoke.MFCreateDXGISurfaceBuffer(&id, (IUnknown*)picture, 0, false, &made).ThrowOnFailure();
        made->SetCurrentLength((uint)Size);
        return new(made);
    }

    Com<IMFMediaBuffer> Read(ID3D11Texture2D* picture)
    {
        var (context, copy) = ((nint)gpu.Context.P, (nint)staging!.P);
        gpu.Context.P->CopyResource((ID3D11Resource*)staging.P, (ID3D11Resource*)picture);
        return Mf.Memory(Size, room =>
        {
            D3D11_MAPPED_SUBRESOURCE seen;
            ((ID3D11DeviceContext*)context)->Map((ID3D11Resource*)copy, 0, D3D11_MAP.D3D11_MAP_READ, 0, &seen);
            for (var row = 0; row < height * 3 / 2; row++)
                Buffer.MemoryCopy((byte*)seen.pData + (long)row * seen.RowPitch, room + (long)row * width, width, width);
            ((ID3D11DeviceContext*)context)->Unmap((ID3D11Resource*)copy, 0);
        });
    }

    void Listen()
    {
        try
        {
            while (true)
            {
                IMFMediaEvent* news;
                if (events!.P->GetEvent(0, &news).Failed)
                    return;  // Dispose した。
                uint about;
                news->GetType(&about);
                news->Release();
                if (about == NeedInput)
                    room.Release();
                else if (about == HaveOutput)
                    Take();
            }
        }
        catch (Exception error)  // 理由の番号ごとに違う例外になる。
        {
            broken = error;
            room.Release();
        }
    }

    void Take()
    {
        while (Mf.Take(transform, width * height, Choose) is { } sample)
            using (sample)
            {
                IMFMediaBuffer* found;
                sample.P->ConvertToContiguousBuffer(&found);
                using var buffer = new Com<IMFMediaBuffer>(found);
                long time;
                sample.P->GetSampleTime(&time);
                byte* data;
                uint length;
                found->Lock(&data, null, &length);
                made(new(data, (int)length), time, Mf.Get(sample.P, PInvoke.MFSampleExtension_CleanPoint) != 0);
                found->Unlock();
                if (Hardware)
                    return;  // 1 枚ごとに知らせが届く。
            }
    }

    void Choose()
    {
        IMFMediaType* found;
        transform.P->GetOutputAvailableType(0, 0, &found).ThrowOnFailure();
        using var type = new Com<IMFMediaType>(found);
        transform.P->SetOutputType(0, found, 0);
    }

    public void Dispose()
    {
        // 作りかけや、壊れて捨てるときもあるので、結果は見ない。
        if (transform is not null)
        {
            transform.P->ProcessMessage(MFT_MESSAGE_TYPE.MFT_MESSAGE_COMMAND_FLUSH, 0);
            transform.P->ProcessMessage(MFT_MESSAGE_TYPE.MFT_MESSAGE_SET_D3D_MANAGER, 0);
            if (Hardware)
                using (var end = transform.As<IMFShutdown>())
                    end.P->Shutdown();  // Listen が終わる。
            listener?.Join();
            activate.P->ShutdownObject();
        }
        foreach (var each in new IDisposable?[] { events, settings, transform, activate, staging, other })
            each?.Dispose();
    }
}