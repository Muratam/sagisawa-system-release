using Windows.Win32.Foundation;
using Windows.Win32.Graphics.Direct3D11;
using Windows.Win32.Graphics.Dxgi.Common;

namespace ComputerUse.Media;

/// <summary>デコードした NV12 を、BGRA のテクスチャに写す。</summary>
sealed unsafe class Develop(Gpu gpu) : IDisposable
{
    (int Width, int Height) size;
    Com<ID3D11VideoProcessorEnumerator>? kinds;
    Com<ID3D11VideoProcessor>? processor;

    /// <summary>texture の slice 枚目の area の範囲を、同じ大きさの into に写す。</summary>
    public void Draw(ID3D11Texture2D* texture, uint slice, RECT area, ID3D11Texture2D* into)
    {
        using var films = gpu.Device.As<ID3D11VideoDevice>();
        using var video = gpu.Context.As<ID3D11VideoContext1>();
        if (size != (area.right - area.left, area.bottom - area.top))
            Prepare(films, video, area.right - area.left, area.bottom - area.top);
        var from = new D3D11_VIDEO_PROCESSOR_INPUT_VIEW_DESC { ViewDimension = D3D11_VPIV_DIMENSION.D3D11_VPIV_DIMENSION_TEXTURE2D };
        from.Anonymous.Texture2D.ArraySlice = slice;
        ID3D11VideoProcessorInputView* before;
        films.P->CreateVideoProcessorInputView((ID3D11Resource*)texture, kinds!, &from, &before);
        using var input = new Com<ID3D11VideoProcessorInputView>(before);
        var to = new D3D11_VIDEO_PROCESSOR_OUTPUT_VIEW_DESC { ViewDimension = D3D11_VPOV_DIMENSION.D3D11_VPOV_DIMENSION_TEXTURE2D };
        ID3D11VideoProcessorOutputView* after;
        films.P->CreateVideoProcessorOutputView((ID3D11Resource*)into, kinds!, &to, &after);
        using var output = new Com<ID3D11VideoProcessorOutputView>(after);
        video.P->VideoProcessorSetStreamSourceRect(processor!, 0, true, &area);
        var stream = new D3D11_VIDEO_PROCESSOR_STREAM { Enable = true, pInputSurface = input };
        video.P->VideoProcessorBlt(processor!, output, 0, 1, &stream);
    }

    void Prepare(ID3D11VideoDevice* films, ID3D11VideoContext1* video, int width, int height)
    {
        Dispose();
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
        processor?.Dispose();
        kinds?.Dispose();
    }
}
