using System.Drawing;
using Windows.Win32.Graphics.Direct3D11;

namespace ComputerUse.Media;

/// <summary>
/// 絵の上に描く形 1 つ。大きさと位置は仮想画面の画素。From から To まで動かした角丸の長方形で、From と To が同じなら円か角丸の枠、違えば帯になる。
/// Level は、何枚目の絵のすぐ上に描くか（0 から）。その上に重なる絵には隠れる。Clip の外には描かない。
/// Inner は角の丸みを除いた大きさの半分、Radius と Alpha は From と To での半径（角の丸み）と濃さ。Stroke は線の太さで、0 なら塗る。Soft は縁をぼかす幅。
/// </summary>
public readonly record struct Ink(int Level, RectangleF Clip, PointF From, PointF To, SizeF Inner, (float From, float To) Radius, (float From, float To) Alpha, Color Color, float Stroke = 0, float Soft = 1);

/// <summary>形を描く。Canvas が、描いている途中で使う。</summary>
sealed unsafe class Pen : IDisposable
{
    const string Shader = """
        cbuffer Ink : register(b0) { float4 place; float4 ends; float2 inner; float2 radii; float stroke; float soft; float2 alphas; float4 color; };
        float4 Corner(uint id : SV_VertexID) : SV_Position
        {
            return float4(place.xy + float2(id & 1, id >> 1) * place.zw, 0, 1);
        }
        // 形の縁からの距離を求め、内側を塗る。
        float4 Paint(float4 at : SV_Position) : SV_Target
        {
            float2 along = ends.zw - ends.xy;
            float part = saturate(dot(at.xy - ends.xy, along) / max(dot(along, along), 0.0001));
            float2 off = abs(at.xy - ends.xy - along * part) - inner;
            float far = length(max(off, 0)) + min(max(off.x, off.y), 0) - lerp(radii.x, radii.y, part);
            if (stroke > 0)
                far = abs(far) - stroke / 2;
            return float4(color.rgb, 1) * (smoothstep(0, 1, 0.5 - far / soft) * lerp(alphas.x, alphas.y, part));
        }
        """;
    const int Size = 80;  // cbuffer のバイト数

    static readonly Lazy<(byte[] Corner, byte[] Paint)> Code = new(() => (Canvas.Compile(Shader, "Corner", "vs_5_0"), Canvas.Compile(Shader, "Paint", "ps_5_0")));

    readonly int width, height;
    readonly Com<ID3D11VertexShader> corner;
    readonly Com<ID3D11PixelShader> paint;
    readonly Com<ID3D11Buffer> numbers;

    public Pen(Gpu gpu, int width, int height)
    {
        (this.width, this.height) = (width, height);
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
        var size = new D3D11_BUFFER_DESC { ByteWidth = Size, BindFlags = D3D11_BIND_FLAG.D3D11_BIND_CONSTANT_BUFFER };
        ID3D11Buffer* buffer;
        device->CreateBuffer(&size, null, &buffer);
        numbers = new(buffer);
    }

    /// <summary>描く先と重ね方は、そのまま使う。シェーダーと定数は替えるので、続けて絵を描くなら戻す。</summary>
    public void Draw(ID3D11DeviceContext* context, IEnumerable<Ink> inks)
    {
        context->VSSetShader(corner, null, 0);
        context->PSSetShader(paint, null, 0);
        var buffer = (nint)numbers.P;
        context->VSSetConstantBuffers(0, 1, (ID3D11Buffer**)&buffer);
        context->PSSetConstantBuffers(0, 1, (ID3D11Buffer**)&buffer);
        var given = stackalloc float[Size / sizeof(float)];
        foreach (var ink in inks)
        {
            var around = Math.Max(ink.Radius.From, ink.Radius.To) + (ink.Stroke + ink.Soft) / 2 + 1;
            var reach = new SizeF(ink.Inner.Width + around, ink.Inner.Height + around);
            var place = RectangleF.Intersect(ink.Clip, RectangleF.FromLTRB(Math.Min(ink.From.X, ink.To.X) - reach.Width, Math.Min(ink.From.Y, ink.To.Y) - reach.Height,
                                                                          Math.Max(ink.From.X, ink.To.X) + reach.Width, Math.Max(ink.From.Y, ink.To.Y) + reach.Height));
            if (place.IsEmpty)
                continue;
            (given[0], given[1], given[2], given[3]) = (place.X / width * 2 - 1, 1 - place.Y / height * 2, place.Width / width * 2, -place.Height / height * 2);
            (given[4], given[5], given[6], given[7]) = (ink.From.X, ink.From.Y, ink.To.X, ink.To.Y);
            (given[8], given[9], given[10], given[11]) = (ink.Inner.Width, ink.Inner.Height, ink.Radius.From, ink.Radius.To);
            (given[12], given[13], given[14], given[15]) = (ink.Stroke, ink.Soft, ink.Alpha.From, ink.Alpha.To);
            (given[16], given[17], given[18], given[19]) = (ink.Color.R / 255f, ink.Color.G / 255f, ink.Color.B / 255f, 1);
            context->UpdateSubresource((ID3D11Resource*)numbers.P, 0, null, given, 0, 0);
            context->Draw(4, 0);
        }
    }

    public void Dispose()
    {
        foreach (var each in new IDisposable[] { numbers, paint, corner })
            each.Dispose();
    }
}
