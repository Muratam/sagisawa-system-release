using System.Runtime.InteropServices;
using Windows.Win32;
using Windows.Win32.Foundation;
using Windows.Win32.Media.MediaFoundation;
using Windows.Win32.System.Com;

namespace ComputerUse.Media;

/// <summary>Media Foundation の、エンコードとデコードに共通の呼び出し</summary>
static unsafe class Mf
{
    public const uint Standard = 1;  // BT.709（MFVideoTransferMatrix_BT709）
    public const uint Narrow = 2;  // 16〜235（MFNominalRange_16_235）

    public static ulong Pair(int high, int low) => (ulong)(uint)high << 32 | (uint)low;
    public static void Set(void* target, Guid name, uint value) => ((IMFAttributes*)target)->SetUINT32(&name, value);
    public static void Set(void* target, Guid name, ulong value) => ((IMFAttributes*)target)->SetUINT64(&name, value);
    public static void Set(void* target, Guid name, Guid value) => ((IMFAttributes*)target)->SetGUID(&name, &value);

    /// <summary>なければ 0</summary>
    public static uint Get(void* from, Guid name)
    {
        uint value;
        return ((IMFAttributes*)from)->GetUINT32(&name, &value).Succeeded ? value : 0;
    }

    public static Com<IMFMediaType> Video(Guid format)
    {
        IMFMediaType* made;
        PInvoke.MFCreateMediaType(&made).ThrowOnFailure();
        Set(made, PInvoke.MF_MT_MAJOR_TYPE, PInvoke.MFMediaType_Video);
        Set(made, PInvoke.MF_MT_SUBTYPE, format);
        return new(made);
    }

    /// <summary>変換（MFT）に、使う GPU を渡す。</summary>
    public static void Use(IMFTransform* transform, Gpu gpu)
    {
        uint token;
        IMFDXGIDeviceManager* made;
        PInvoke.MFCreateDXGIDeviceManager(&token, &made).ThrowOnFailure();
        using var manager = new Com<IMFDXGIDeviceManager>(made);
        made->ResetDevice((IUnknown*)gpu.Device.P, token);
        transform->ProcessMessage(MFT_MESSAGE_TYPE.MFT_MESSAGE_SET_D3D_MANAGER, (nuint)made).ThrowOnFailure();
    }

    public static void Begin(IMFTransform* transform)
    {
        transform->ProcessMessage(MFT_MESSAGE_TYPE.MFT_MESSAGE_NOTIFY_BEGIN_STREAMING, 0).ThrowOnFailure();
        transform->ProcessMessage(MFT_MESSAGE_TYPE.MFT_MESSAGE_NOTIFY_START_OF_STREAM, 0).ThrowOnFailure();
    }

    public delegate void Filling(byte* room);

    /// <summary>CPU のメモリに置いた中身</summary>
    public static Com<IMFMediaBuffer> Memory(int size, Filling fill)
    {
        IMFMediaBuffer* made;
        PInvoke.MFCreateMemoryBuffer((uint)size, &made).ThrowOnFailure();
        byte* room;
        made->Lock(&room, null, null);
        fill(room);
        made->Unlock();
        made->SetCurrentLength((uint)size);
        return new(made);
    }

    /// <summary>変換に 1 つ渡す。time は 100 ナノ秒の単位</summary>
    public static HRESULT Give(IMFTransform* transform, IMFMediaBuffer* buffer, long time, long duration)
    {
        IMFSample* made;
        PInvoke.MFCreateSample(&made).ThrowOnFailure();
        using var sample = new Com<IMFSample>(made);
        made->AddBuffer(buffer);
        made->SetSampleTime(time);
        made->SetSampleDuration(duration);
        return transform->ProcessInput(0, made, 0);
    }

    /// <summary>変換から 1 つ受け取る。まだなければ null。出てくる形が変わったら、change を呼んで取り直す。room は、入れ物をこちらで用意するときの大きさ</summary>
    public static Com<IMFSample>? Take(IMFTransform* transform, int room, Action change)
    {
        const uint Provides = 0x100;  // MFT_OUTPUT_STREAM_PROVIDES_SAMPLES
        while (true)
        {
            MFT_OUTPUT_STREAM_INFO about;
            transform->GetOutputStreamInfo(0, &about);
            var given = new MFT_OUTPUT_DATA_BUFFER();
            if ((about.dwFlags & Provides) == 0)
            {
                IMFMediaBuffer* made;
                PInvoke.MFCreateMemoryBuffer(Math.Max(about.cbSize, (uint)room), &made).ThrowOnFailure();
                using var buffer = new Com<IMFMediaBuffer>(made);
                PInvoke.MFCreateSample(&given.pSample).ThrowOnFailure();
                given.pSample->AddBuffer(made);
            }
            uint status;
            var result = transform->ProcessOutput(0, 1, &given, &status);
            if (given.pEvents != null)
                ((IUnknown*)given.pEvents)->Release();
            var sample = new Com<IMFSample>(given.pSample);
            if (result.Succeeded)
                return sample;
            sample.Dispose();
            if (result == HRESULT.MF_E_TRANSFORM_NEED_MORE_INPUT)
                return null;
            if (result != HRESULT.MF_E_TRANSFORM_STREAM_CHANGE)
                result.ThrowOnFailure();
            change();
        }
    }
}