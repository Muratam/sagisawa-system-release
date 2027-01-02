using Windows.Win32.Foundation;

namespace ComputerUse;

/// <summary>映像で見せる操作の種類。Move は動かすだけ、Press・Drag・Drop はドラッグの始まり・途中・終わり、Enter は入力。Cancel は、離さずにやめたドラッグで、映像では見せない。見え方は Pointer.cs が決める。</summary>
enum Gesture { Move, Click, Right, Press, Drag, Drop, Enter, Cancel }

/// <summary>
/// 1 つの操作の位置と種類。作業プロセスが、相手に送るときに知らせる。窓口（Streams.cs）が、配信が使う窓の分だけを合成役（Stage.cs）に渡し、頼まれていれば管理するホストにも知らせる（Trail.cs）。
/// Window は窓のハンドル。At と Area（対象の部品）は、窓の見える枠の左上から数えた画素で、分からなければ null。入力した文字やキーは載せない。
/// </summary>
sealed record Mark(long Window, Gesture Gesture, Point? At, Place? Area, int Count = 1);

/// <summary>操作の位置と種類を知らせる。応答と同じ標準出力に、電文を 1 行足すだけで、返事は待たない。受ける側は、列に入れてすぐに次を読む。</summary>
sealed partial class Elements
{
    /// <summary>部品の操作（Acts）の見せ方。ないものは見せない。</summary>
    static readonly Dictionary<string, Gesture> Gestures = new()
    {
        ["invoke"] = Gesture.Click, ["check"] = Gesture.Click, ["select"] = Gesture.Move, ["expand"] = Gesture.Move, ["fill"] = Gesture.Enter,
    };

    /// <summary>部品の操作を知らせる。マウスは使わないので、位置は部品の見えている所の真ん中とする。見えていなければ知らせない。</summary>
    void Show(string operation, HWND window, Part part, Rectangle frame)
    {
        if (Gestures.TryGetValue(operation, out var gesture) && Visible(part, frame) is { } area)
            show(new(window, gesture, gesture == Gesture.Enter ? null : new(area.X + area.Width / 2, area.Y + area.Height / 2), area));
    }

    /// <summary>部品の、窓の中に見えている範囲。なければ null。</summary>
    static Place? Visible(Part part, Rectangle frame) =>
        !part.Element.CachedIsOffscreen && Rectangle.Intersect(part.Place(frame), new(Point.Empty, frame.Size)) is { Width: > 0, Height: > 0 } area ? new(area.X, area.Y, area.Width, area.Height) : null;
}
