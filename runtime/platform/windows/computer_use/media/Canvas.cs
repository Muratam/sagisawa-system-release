using System.Drawing;
using System.Runtime.InteropServices;
using System.Text;
using Windows.Win32;
using Windows.Win32.Graphics.Direct3D;
using Windows.Win32.Graphics.Direct3D11;
using Windows.Win32.Graphics.Dxgi.Common;

namespace ComputerUse.Media;

/// <summary>枠への収め方。contain は全体を収め、cover は枠を埋めてはみ出した分を切り、fill は縦横比を変えて埋める。</summary>
public enum Fit { Contain, Cover, Fill }

/// <summary>重ねる 1 枚。Place は、仮想画面の上の枠。</summary>
public readonly record struct Layer(Picture Picture, Rectangle Place, Fit Fit)
{
    /// <summary>仮想画面のどこに、絵のどの部分を描くか。</summary>
    public (RectangleF Place, RectangleF Part) Arrange()
    {
        var (place, picture) = ((RectangleF)Place, Picture);
        var (wide, high) = (place.Width / picture.Width, place.Height / picture.Height);
        var scale = Fit == Fit.Cover ? Math.Max(wide, high) : Math.Min(wide, high);
        RectangleF Middle(RectangleF of, float width, float height) => new(of.X + (of.Width - width) / 2, of.Y + (of.Height - height) / 2, width, height);
        var whole = new RectangleF(0, 0, picture.Width, picture.Height);
        return Fit switch
        {
            Fit.Contain => (Middle(place, picture.Width * scale, picture.Height * scale), whole),
            Fit.Cover => (place, Middle(whole, place.Width / scale, place.Height / scale)),
            _ => (place, whole),
        };
    }
}

/// <summary>仮想画面。重ねて BGRA に描き、エンコードに渡す NV12（BT.709、16〜235）に変える。どちらも GPU の中で行う。</summary>
public sealed unsafe class Canvas : IDisposable
{
    const string Shader = """
        cbuffer Layer : register(b0) { float4 place; float4 content; float2 texel; float2 taps; };
        Texture2D image : register(t0);
        SamplerState linearly : register(s0);
        struct Vertex { float4 position : SV_Position; float2 uv : TEXCOORD0; };
        Vertex Corner(uint id : SV_VertexID)
        {
            Vertex made;
            float2 at = float2(id & 1, id >> 1);
            made.position = float4(place.xy + at * place.zw, 0, 1);
            made.uv = content.xy + at * content.zw;
            return made;
        }
        // 縮めるときは、1 画素に入る元の画素を数回に分けて読み、平均する。1 回だけ読むと、細い線や字が欠ける。
        float4 Paint(Vertex from) : SV_Target
        {
            float2 across = float2(ddx(from.uv.x), ddy(from.uv.y));
            float4 sum = 0;
            [loop] for (float y = 0; y < taps.y; y++)
                [loop] for (float x = 0; x < taps.x; x++)
                    sum += image.SampleLevel(linearly, clamp(from.uv + ((float2(x, y) + 0.5) / taps - 0.5) * across, content.xy + texel * 0.5, content.xy + content.zw - texel * 0.5), 0);
            return sum / (taps.x * taps.y);
        }
        """;
    const int Taps = 4;  // 縦横それぞれ、1 画素に読む回数の上限

    static readonly Lazy<(byte[] Corner, byte[] Paint)> Code = new(() => (Compile(Shader, "Corner", "vs_5_0"), Compile(Shader, "Paint", "ps_5_0")));

    readonly Gpu gpu;
    readonly int width, height;
    readonly Com<ID3D11VertexShader> corner;
    readonly Com<ID3D11PixelShader> paint;
    readonly Com<ID3D11Buffer> numbers;
    readonly Com<ID3D11SamplerState> sampler;
    readonly Com<ID3D11BlendState> over;
    readonly Com<ID3D11Texture2D> bgra, nv12;
    readonly Com<ID3D11RenderTargetView> target;
    readonly Com<ID3D11VideoContext1> video;
    readonly Com<ID3D11VideoProcessorEnumerator> kinds;
    readonly Com<ID3D11VideoProcessor> processor;
    readonly Com<ID3D11VideoProcessorInputView> input;
    readonly Com<ID3D11VideoProcessorOutputView> output;
    readonly Pen pen;

    public Canvas(Gpu gpu, int width, int height)
    {
        (this.gpu, this.width, this.height, pen) = (gpu, width, height, new(gpu, width, height));
        var device = gpu.Device.P;
        fixed (byte* first = Code.Value.Corner, second = Code.Value.Paint)
        {
            ID3D11VertexShader* one;
            device->CreateVertexShader(first, (nuint)Code.Value.Corner.Length, null, &one);
            corner = new(one);
            ID3D11PixelShader* two;
            device->CreatePixelShader(second, (nuint)Code.Value.Paint.Length, null, &two);
            paint = new(two);
        }
        var size = new D3D11_BUFFER_DESC { ByteWidth = 48, BindFlags = D3D11_BIND_FLAG.D3D11_BIND_CONSTANT_BUFFER };
        ID3D11Buffer* buffer;
        device->CreateBuffer(&size, null, &buffer);
        numbers = new(buffer);
        const D3D11_TEXTURE_ADDRESS_MODE Clamp = D3D11_TEXTURE_ADDRESS_MODE.D3D11_TEXTURE_ADDRESS_CLAMP;
        var way = new D3D11_SAMPLER_DESC
        {
            Filter = D3D11_FILTER.D3D11_FILTER_MIN_MAG_MIP_LINEAR, AddressU = Clamp, AddressV = Clamp, AddressW = Clamp, ComparisonFunc = D3D11_COMPARISON_FUNC.D3D11_COMPARISON_NEVER, MaxLOD = float.MaxValue,
        };
        ID3D11SamplerState* state;
        device->CreateSamplerState(&way, &state);
        sampler = new(state);
        var mix = new D3D11_BLEND_DESC();  // 窓の丸い角などの透けた所に、奥を見せる。
        mix.RenderTarget._0 = new()
        {
            BlendEnable = true, SrcBlend = D3D11_BLEND.D3D11_BLEND_ONE, DestBlend = D3D11_BLEND.D3D11_BLEND_INV_SRC_ALPHA, BlendOp = D3D11_BLEND_OP.D3D11_BLEND_OP_ADD,
            SrcBlendAlpha = D3D11_BLEND.D3D11_BLEND_ONE, DestBlendAlpha = D3D11_BLEND.D3D11_BLEND_INV_SRC_ALPHA, BlendOpAlpha = D3D11_BLEND_OP.D3D11_BLEND_OP_ADD,
            RenderTargetWriteMask = 0b1111,
        };
        ID3D11BlendState* blend;
        device->CreateBlendState(&mix, &blend);
        over = new(blend);

        bgra = gpu.Texture(width, height, DXGI_FORMAT.DXGI_FORMAT_B8G8R8A8_UNORM, D3D11_BIND_FLAG.D3D11_BIND_RENDER_TARGET | D3D11_BIND_FLAG.D3D11_BIND_SHADER_RESOURCE);
        nv12 = gpu.Texture(width, height, DXGI_FORMAT.DXGI_FORMAT_NV12, D3D11_BIND_FLAG.D3D11_BIND_RENDER_TARGET);
        ID3D11RenderTargetView* view;
        device->CreateRenderTargetView((ID3D11Resource*)bgra.P, null, &view);
        target = new(view);

        using var films = gpu.Device.As<ID3D11VideoDevice>();
        video = gpu.Context.As<ID3D11VideoContext1>();
        var rate = new DXGI_RATIONAL { Numerator = 30, Denominator = 1 };  // 色の変換だけに使うので、実際の fps でなくてよい。
        var content = new D3D11_VIDEO_PROCESSOR_CONTENT_DESC
        {
            InputFrameFormat = D3D11_VIDEO_FRAME_FORMAT.D3D11_VIDEO_FRAME_FORMAT_PROGRESSIVE, InputFrameRate = rate, OutputFrameRate = rate, InputWidth = (uint)width, InputHeight = (uint)height,
            OutputWidth = (uint)width, OutputHeight = (uint)height, Usage = D3D11_VIDEO_USAGE.D3D11_VIDEO_USAGE_OPTIMAL_SPEED,
        };
        ID3D11VideoProcessorEnumerator* found;
        films.P->CreateVideoProcessorEnumerator(&content, &found);
        kinds = new(found);
        ID3D11VideoProcessor* made;
        films.P->CreateVideoProcessor(kinds, 0, &made);
        processor = new(made);
        var into = new D3D11_VIDEO_PROCESSOR_INPUT_VIEW_DESC { ViewDimension = D3D11_VPIV_DIMENSION.D3D11_VPIV_DIMENSION_TEXTURE2D };
        ID3D11VideoProcessorInputView* before;
        films.P->CreateVideoProcessorInputView((ID3D11Resource*)bgra.P, kinds, &into, &before);
        input = new(before);
        var from = new D3D11_VIDEO_PROCESSOR_OUTPUT_VIEW_DESC { ViewDimension = D3D11_VPOV_DIMENSION.D3D11_VPOV_DIMENSION_TEXTURE2D };
        ID3D11VideoProcessorOutputView* after;
        films.P->CreateVideoProcessorOutputView((ID3D11Resource*)nv12.P, kinds, &from, &after);
        output = new(after);
        video.P->VideoProcessorSetStreamColorSpace1(processor, 0, DXGI_COLOR_SPACE_TYPE.DXGI_COLOR_SPACE_RGB_FULL_G22_NONE_P709);
        video.P->VideoProcessorSetOutputColorSpace1(processor, DXGI_COLOR_SPACE_TYPE.DXGI_COLOR_SPACE_YCBCR_STUDIO_G22_LEFT_P709);
        video.P->VideoProcessorSetStreamAutoProcessingMode(processor, 0, false);  // GPU の設定による画質の補正をかけさせない。
    }

    internal static byte[] Compile(string shader, string entry, string kind)
    {
        var text = Encoding.UTF8.GetBytes(shader);
        var (name, goal) = (Encoding.ASCII.GetBytes(entry + "\0"), Encoding.ASCII.GetBytes(kind + "\0"));
        ID3DBlob* code, errors = null;
        fixed (byte* source = text, first = name, second = goal)
            if (PInvoke.D3DCompile(source, (nuint)text.Length, default, null, null, new(first), new(second), 0, 0, &code, &errors).Failed)
                throw new InvalidOperationException(Marshal.PtrToStringUTF8((nint)errors->GetBufferPointer()));
        using var made = new Com<ID3DBlob>(code);
        return new ReadOnlySpan<byte>(code->GetBufferPointer(), (int)code->GetBufferSize()).ToArray();
    }

    /// <summary>奥から順に重ねる。inks は、それぞれの Level の絵のすぐ上に描く。</summary>
    public void Draw(IReadOnlyList<Layer> layers, Color background, IReadOnlyList<Ink> inks)
    {
        var context = gpu.Context.P;
        var color = stackalloc float[] { background.R / 255f, background.G / 255f, background.B / 255f, 1 };
        context->ClearRenderTargetView(target, color);
        var view = target.P;
        context->OMSetRenderTargets(1, &view, null);
        context->OMSetBlendState(over, (float*)null, uint.MaxValue);
        var whole = new D3D11_VIEWPORT { Width = width, Height = height, MaxDepth = 1 };
        context->RSSetViewports(1, &whole);
        context->IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY.D3D11_PRIMITIVE_TOPOLOGY_TRIANGLESTRIP);
        context->IASetInputLayout(null);
        var (buffer, state) = ((nint)numbers.P, (nint)sampler.P);
        context->PSSetSamplers(0, 1, (ID3D11SamplerState**)&state);
        var given = stackalloc float[12];
        var ready = false;
        for (var level = 0; level < layers.Count; level++)
        {
            var layer = layers[level];
            if (!ready)
            {
                context->VSSetShader(corner, null, 0);
                context->PSSetShader(paint, null, 0);
                context->VSSetConstantBuffers(0, 1, (ID3D11Buffer**)&buffer);
                context->PSSetConstantBuffers(0, 1, (ID3D11Buffer**)&buffer);
                ready = true;
            }
            var texture = (ID3D11Texture2D*)layer.Picture.Texture;
            D3D11_TEXTURE2D_DESC about;
            texture->GetDesc(&about);
            var (place, part) = layer.Arrange();
            (given[0], given[1], given[2], given[3]) = (place.X / width * 2 - 1, 1 - place.Y / height * 2, place.Width / width * 2, -place.Height / height * 2);
            (given[4], given[5], given[6], given[7]) = (part.X / about.Width, part.Y / about.Height, part.Width / about.Width, part.Height / about.Height);
            (given[8], given[9]) = (1f / about.Width, 1f / about.Height);
            (given[10], given[11]) = (Math.Clamp(MathF.Ceiling(part.Width / place.Width), 1, Taps), Math.Clamp(MathF.Ceiling(part.Height / place.Height), 1, Taps));
            context->UpdateSubresource((ID3D11Resource*)numbers.P, 0, null, given, 0, 0);
            ID3D11ShaderResourceView* image;
            gpu.Device.P->CreateShaderResourceView((ID3D11Resource*)texture, null, &image);
            context->PSSetShaderResources(0, 1, &image);
            context->Draw(4, 0);
            image->Release();
            if (inks.Any(each => each.Level == level))
            {
                pen.Draw(context, inks.Where(each => each.Level == level));
                ready = false;
            }
        }
        ID3D11ShaderResourceView* none = null;
        context->PSSetShaderResources(0, 1, &none);
        ID3D11RenderTargetView* nowhere = null;
        context->OMSetRenderTargets(1, &nowhere, null);
    }

    /// <summary>Draw で描いた絵を NV12 にする。次に呼ぶまで使える。</summary>
    public nint Convert()
    {
        var stream = new D3D11_VIDEO_PROCESSOR_STREAM { Enable = true, pInputSurface = input };
        video.P->VideoProcessorBlt(processor, output, 0, 1, &stream);
        gpu.Flush();
        return (nint)nv12.P;
    }

    /// <summary>Draw で描いた絵を読む。1 画素は B・G・R・A の 4 バイトで、行の間に隙間はない。</summary>
    public byte[] Read()
    {
        using var staging = gpu.Texture(width, height, DXGI_FORMAT.DXGI_FORMAT_B8G8R8A8_UNORM, 0, read: true);
        var context = gpu.Context.P;
        context->CopyResource((ID3D11Resource*)staging.P, (ID3D11Resource*)bgra.P);
        D3D11_MAPPED_SUBRESOURCE seen;
        context->Map((ID3D11Resource*)staging.P, 0, D3D11_MAP.D3D11_MAP_READ, 0, &seen);
        var data = new byte[width * height * 4];
        for (var row = 0; row < height; row++)
            Marshal.Copy((nint)seen.pData + row * (nint)seen.RowPitch, data, row * width * 4, width * 4);
        context->Unmap((ID3D11Resource*)staging.P, 0);
        return data;
    }

    public void Dispose()
    {
        foreach (var each in new IDisposable[] { pen, output, input, processor, kinds, video, target, nv12, bgra, over, sampler, numbers, paint, corner })
            each.Dispose();
    }
}
