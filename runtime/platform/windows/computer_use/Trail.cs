namespace ComputerUse;

/// <summary>
/// 配信のソース 1 つの、最近の操作の位置と種類。管理するホストが want の pointer で頼み、窓を載せてよい間だけ、窓口（Streams.cs）が持つ。
/// 続く移動・ドラッグの途中・入力は、最新の 1 つにまとめる。
/// </summary>
sealed class Trail
{
    const int Most = 16;
    static readonly HashSet<string> Running = ["move", "drag_move", "input"];  // まとめてよく、急いで知らせない操作

    readonly List<HaveAct> acts = [];

    /// <summary>窓の絵の大きさ。最後に分かったもの。まだなら null</summary>
    public Size? Size;

    /// <summary>have に載せる分。Tell を呼ぶまで変わらない。</summary>
    public HaveAct[] Told { get; private set; } = [];

    /// <summary>まだ知らせていない操作がある。Urgent なら、すぐに知らせる。</summary>
    public bool Waiting { get; private set; }
    public bool Urgent { get; private set; }

    /// <summary>at は操作の時刻。位置は、分からなければ対象の部品の真ん中とし、どちらもなければ覚えない。</summary>
    public void Add(Mark mark, long at)
    {
        PointF? found = mark.At is { } point ? point : mark.Area is { } area ? new(area.X + area.Width / 2f, area.Y + area.Height / 2f) : null;
        if (found is not { } place || Size is not { } size)
            return;
        var action = mark.Gesture switch
        {
            Gesture.Move => "move",
            Gesture.Click => mark.Count > 1 ? "double_click" : "click",
            Gesture.Right => "right_click",
            Gesture.Press => "drag_start",
            Gesture.Drag => "drag_move",
            Gesture.Drop => "drag_end",
            Gesture.Cancel => "drag_cancel",
            _ => "input",
        };
        if (Running.Contains(action) && acts.Count > 0 && acts[^1].Action == action)
            acts.RemoveAt(acts.Count - 1);
        else if (acts.Count == Most)
            acts.RemoveAt(0);
        acts.Add(new(at, action, Math.Round(place.X / (double)size.Width, 5), Math.Round(place.Y / (double)size.Height, 5)));
        (Waiting, Urgent) = (true, Urgent || !Running.Contains(action));
    }

    public void Tell() => (Told, Waiting, Urgent) = ([.. acts], false, false);
}
