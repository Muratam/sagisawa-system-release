using ComputerUse.Media;

namespace ComputerUse;

/// <summary>
/// 操作を映像で見せるカーソル。配信の仮想画面ごとに 1 つあり、最後に操作した所に残って、しばらくすると消える。
/// 届いた操作（Mark）と時刻だけから、今描く形を決める。描くのは media/Ink.cs。時刻はミリ秒で、進むだけならどの時計でもよい。
/// 位置は窓の中の点で覚え、描くたびに、その窓を映している所に直す。映していない窓の分は描かない。
/// 大きさ・時間・色は、Chrome のページの上に出すもの（runtime/chrome/extension/glow.js）とそろえている。片方だけ変えない。
/// </summary>
sealed class Pointer
{
    // 時間（ミリ秒）
    const double Appear = 150;  // 出るか、消える途中から戻る。
    const double Near = 80, Far = 180;  // 移動。遠いほど長い。
    const double Tail = 250;  // 移動の光と、ドラッグの軌跡が、終わってから消えるまで
    const double Calm = 2500;  // ふだんの波紋の周期
    const double Burst = 400, Again = 150;  // クリックの波紋と、ダブルクリックの次の波紋までの間
    const double Push = 90, Lift = 170;  // クリックで、中心が縮む、戻る
    const double Light = 80, Shade = 350, Framed = 600;  // 枠が出きる、薄れ始める、消える
    const double Idle = 5000, Weaken = 300, Shrink = 400;  // 最後の操作から消え始めるまで、波紋が弱まる、中心へ縮む
    const double Grasp = 1000;  // ドラッグの続きがこれだけ届かなければ、途中で終わったとみなす。

    // 大きさ（仮想画面の画素）。Dot から Glow までは半径
    const float Dot = 3, Rim = 9, CalmMost = 20, BurstLeast = 6, BurstMost = 28, Glow = 24;
    const float Long = 600;  // これより遠い移動は、どれも Far で着く。
    const float TailMost = 140;  // 移動の光の長さの上限。画面を横切る線にしない。
    const float Corner = 7, Margin = 3;  // 枠の角の丸みと、対象との間

    static readonly Color Cyan = Color.FromArgb(0x47, 0xC8, 0xE6), Sky = Color.FromArgb(0x92, 0xC2, 0xFF), White = Color.White, Navy = Color.FromArgb(0x25, 0x2B, 0x49), Violet = Color.FromArgb(0x8B, 0x7C, 0xFF);
    static readonly RectangleF Everywhere = new(-1e5f, -1e5f, 2e5f, 2e5f);

    /// <summary>窓の中の点。Source は、WantSource の Key。</summary>
    readonly record struct Spot(string Source, PointF At);

    /// <summary>窓を映している所。Level は下から何枚目か。Place は仮想画面の範囲、Part はそこに映る絵の範囲。</summary>
    readonly record struct Pane(int Level, RectangleF Place, RectangleF Part)
    {
        public PointF On(PointF at) => new(Place.X + (at.X - Part.X) * Place.Width / Part.Width, Place.Y + (at.Y - Part.Y) * Place.Height / Part.Height);
    }

    /// <summary>描く場所。Level と Clip は Ink と同じ。</summary>
    readonly record struct Seat(int Level, RectangleF Clip, PointF At);

    sealed record Trip(string Source, PointF From, double Left, double Arrives);  // 移動。From は仮想画面の点、Source は出た窓
    sealed record Wave(Spot Spot, double Start, Color Color);
    sealed record Grip(Spot Spot, double? Freed);  // ドラッグ。Spot は始点
    sealed record Box(string Source, Place Area, double First, double Last);

    Spot? spot;  // カーソルの位置か、移動の行き先。消えていれば null
    Trip? trip;
    Grip? grip;
    Box? box;
    List<Wave> waves = [];
    double last, size;  // 最後の操作の時刻と、そのときのカーソルの大きさ（Size）
    IReadOnlyList<(string Source, Layer Layer)> shown = [];  // 最後に描いたときに映していた窓。下から順

    /// <summary>操作が届いた。source は、この仮想画面が映している窓。前の演出を待たずに、新しい位置に向かう。</summary>
    public void Take(string source, Mark mark, double now)
    {
        Settle(now);
        var was = Size(now);
        waves = [.. waves.Select(each => each with { Start = Math.Min(each.Start, now) })];  // 着く前に次の操作が来たら、すぐ出す。
        if (mark.At is { } point && new Spot(source, point) is var next && next != spot)
        {
            var from = Now(now);
            if (from is null)
                was = 0;  // 見えていない所からは動かさず、次の位置に出す。
            trip = mark.Gesture != Gesture.Drag && from is { } start && Find(source) is { } pane
                ? new(spot!.Value.Source, start.At, now, now + Near + (Far - Near) * Math.Min(1, Distance(start.At, pane.On(point)) / Long)) : null;
            spot = next;
        }
        if (mark.At is not null || spot?.Source == source)  // 別の窓への入力では、前の窓のカーソルを長く残さない。
            (size, last) = (was, now);
        if (mark.Area is { } area)
            box = new(source, area, box is { } old && (old.Source, old.Area) == (source, area) ? old.First : now, now);
        if (spot is not { } here || mark.At is null)
            return;
        if (mark.Gesture == Gesture.Press)
            grip = new(here, null);
        else if (mark.Gesture != Gesture.Drag && grip is { Freed: null })
            grip = grip with { Freed = now };
        if (mark.Gesture is Gesture.Click or Gesture.Right or Gesture.Drop)
            for (var each = 0; each < mark.Count; each++)
                waves.Add(new(here, Math.Max(now, trip?.Arrives ?? now) + each * Again, mark.Gesture == Gesture.Right ? Violet : Cyan));
    }

    /// <summary>映すのをやめた窓の分を、すぐに忘れる。</summary>
    public void Keep(Func<string, bool> wanted)
    {
        if (spot is { } at && !wanted(at.Source))
            Forget();
        if (box is not null && !wanted(box.Source))
            box = null;
        waves.RemoveAll(each => !wanted(each.Spot.Source));
    }

    /// <summary>今描く形。下から順。layers は、今映している窓で、下から順。何も出していなければ空。</summary>
    public IReadOnlyList<Ink> Draw(IReadOnlyList<(string Source, Layer Layer)> layers, double now)
    {
        shown = layers;
        Settle(now);
        if (trip is not null && Find(trip.Source) is null)  // 出た窓を外したか隠したら、その場所を見せない。
            trip = null;
        var inks = new List<Ink>();
        if (box is not null)
            Draw(inks, box, now);
        if (grip is not null)
            Draw(inks, grip, now);
        if (trip is not null)
            Draw(inks, trip, now);
        foreach (var wave in waves)
            Draw(inks, wave, now);
        if (Now(now) is { } seat)
            Draw(inks, seat, now);
        return inks;
    }

    void Forget() => (spot, trip, grip) = (null, null, null);

    /// <summary>消え切った物を忘れる。</summary>
    void Settle(double now)
    {
        waves.RemoveAll(each => now - each.Start >= Burst);
        if (box is not null && now - box.Last >= Framed)
            box = null;
        if (grip is not null && Released(grip, now) >= Tail)
            grip = null;
        if (now - last >= Idle + Weaken + Shrink)
            Forget();
    }

    // --- 位置と時間 ---

    /// <summary>カーソルの大きさ。0 なら見えず、1 ならふだんの大きさ</summary>
    double Size(double now) => spot is null ? 0 : (size + (1 - size) * Rush((now - last) / Appear)) * (1 - Smooth((now - last - Idle - Weaken) / Shrink));

    /// <summary>ドラッグを終えてからの時間。続いていれば 0</summary>
    double Released(Grip grip, double now) => grip.Freed is { } freed ? now - freed : Math.Max(0, now - last - Grasp);

    /// <summary>カーソルの今の位置。映していなければ null。別の窓へ移る途中は、窓の外も通る。</summary>
    Seat? Now(double now) => spot is not { } target || Sit(target) is not { } to ? null : trip is not null && now < trip.Arrives ? Along(trip, to, Smooth((now - trip.Left) / (trip.Arrives - trip.Left))) : to;

    /// <summary>移動を part（0 から 1）まで進めた所。別の窓へ移るときは、どちらの窓よりも上に描く。</summary>
    Seat Along(Trip trip, Seat to, double part)
    {
        var at = new PointF(trip.From.X + (to.At.X - trip.From.X) * (float)part, trip.From.Y + (to.At.Y - trip.From.Y) * (float)part);
        return spot!.Value.Source == trip.Source ? to with { At = at } : new(Math.Max(to.Level, Find(trip.Source)?.Level ?? 0), Everywhere, at);
    }

    /// <summary>窓の中の点を描く場所。窓を映していないか、切り抜いた外なら null。</summary>
    Seat? Sit(Spot spot) => Find(spot.Source) is { } pane && pane.On(spot.At) is var at && pane.Place.Contains(at) ? new(pane.Level, pane.Place, at) : null;

    /// <summary>窓を映している所。同じ窓が 2 か所にあれば、上の方。</summary>
    Pane? Find(string source)
    {
        for (var level = shown.Count - 1; level >= 0; level--)
            if (shown[level].Source == source)
            {
                var (place, part) = shown[level].Layer.Arrange();
                return new(level, place, part);
            }
        return null;
    }

    static float Distance(PointF one, PointF other) => MathF.Sqrt((one.X - other.X) * (one.X - other.X) + (one.Y - other.Y) * (one.Y - other.Y));

    /// <summary>0 から 1 まで、滑らかに加速して減速する。</summary>
    static double Smooth(double part) => Math.Clamp(part, 0, 1) is var at ? at * at * (3 - 2 * at) : 0;

    /// <summary>0 から 1 まで、速く始まり、ゆっくり終わる。</summary>
    static double Rush(double part) => 1 - Math.Pow(1 - Math.Clamp(part, 0, 1), 3);

    // --- 形 ---

    void Draw(List<Ink> inks, Seat seat, double now)
    {
        var (whole, still) = ((float)Size(now), now - last);
        var held = grip is not null && Released(grip, now) == 0;
        var press = held ? 1 : (float)waves.Select(each => now - each.Start).Select(each => Smooth(each / Push) * (1 - Smooth((each - Push) / Lift))).DefaultIfEmpty(0).Max();
        inks.Add(Disc(seat, Glow / 2 * whole, Sky, 0.5f, Glow * whole));
        foreach (var shift in held ? [] : still < Calm / 2 ? [0] : new[] { 0, 0.5 })  // 2 つ目は、1 つ目が半分広がってから
        {
            var part = (still / Calm + shift) % 1;
            var calm = Math.Clamp(1 - (still - Idle) / Weaken, 0, 1) * whole;
            Ring(inks, seat, Rim + (CalmMost - Rim) * (float)part, 1, Sky, (float)(calm * 0.6 * (1 - part) * Math.Min(1, part * 6)));
        }
        var breath = 0.4f * (float)Math.Sin(still / Calm * Math.PI * 2);
        Ring(inks, seat, (Rim + breath) * (1 - 0.25f * press) * whole, held ? 3 : 1.5f, Sky, whole);
        Ring(inks, seat, (Dot + 0.5f) * (1 - 0.3f * press) * whole, 1, White, whole);
        inks.Add(Disc(seat, Dot * (1 - 0.3f * press) * whole, Cyan, 1));
    }

    void Draw(List<Ink> inks, Wave wave, double now)
    {
        var part = (now - wave.Start) / Burst;
        if (part >= 0 && Sit(wave.Spot) is { } seat)
            Ring(inks, seat, BurstLeast + (BurstMost - BurstLeast) * (float)Rush(part), 3 - 1.5f * (float)part, wave.Color, (float)(1 - Smooth(part)));
    }

    /// <summary>移動の光。後ろほど細く、薄い。後ろの端は、カーソルに遅れて追い付く。</summary>
    void Draw(List<Ink> inks, Trip trip, double now)
    {
        var left = (float)Math.Min(1, 1 - (now - trip.Arrives) / Tail);
        if (left <= 0 || spot is not { } target || Sit(target) is not { } to)
            return;
        var (head, tail) = (Along(trip, to, Smooth((now - trip.Left) / (trip.Arrives - trip.Left))), Along(trip, to, Smooth((now - trip.Left) / (trip.Arrives - trip.Left + Tail))).At);
        var cut = Math.Min(1, TailMost / Math.Max(1, Distance(head.At, tail)));
        tail = new(head.At.X + (tail.X - head.At.X) * cut, head.At.Y + (tail.Y - head.At.Y) * cut);
        foreach (var (color, half, alpha) in new[] { (Navy, 5f, 0.25f), (White, 4f, 0.5f), (Cyan, 3f, 0.95f) })
            inks.Add(new(head.Level, head.Clip, tail, head.At, SizeF.Empty, (0, half), (0, alpha * left), color));
    }

    /// <summary>ドラッグの軌跡と、始点の薄い輪。移動の光と違い、始点まで同じ太さで残す。</summary>
    void Draw(List<Ink> inks, Grip grip, double now)
    {
        var left = (float)(1 - Released(grip, now) / Tail);
        if (left <= 0 || Sit(grip.Spot) is not { } from || Now(now) is not { } to)
            return;
        Ring(inks, from, Rim, 1.5f, Sky, 0.6f * left);
        Edge(inks, 3, Cyan, 0.85f * left, (color, width, alpha) => new(to.Level, to.Clip, from.At, to.At, SizeF.Empty, (width / 2, width / 2), (alpha, alpha), color));
    }

    /// <summary>対象の枠と、ごく薄い背景</summary>
    void Draw(List<Ink> inks, Box box, double now)
    {
        if (Find(box.Source) is not { } pane)
            return;
        var strength = (float)(Math.Min(1, (now - box.First) / Light) * (1 - Smooth((now - box.Last - Shade) / (Framed - Shade))));
        var (one, two) = (pane.On(new(box.Area.X, box.Area.Y)), pane.On(new(box.Area.X + box.Area.Width, box.Area.Y + box.Area.Height)));
        var half = new SizeF((two.X - one.X) / 2 + Margin, (two.Y - one.Y) / 2 + Margin);
        var round = Math.Min(Corner, Math.Min(half.Width, half.Height));
        var middle = new PointF((one.X + two.X) / 2, (one.Y + two.Y) / 2);
        Ink Shape(Color color, float width, float alpha) => new(pane.Level, pane.Place, middle, middle, new(half.Width - round, half.Height - round), (round, round), (alpha, alpha), color, width);
        inks.Add(Shape(Cyan, 0, 0.1f * strength));
        Edge(inks, 1.5f, Cyan, 0.75f * strength, Shape);
    }

    static Ink Disc(Seat seat, float radius, Color color, float alpha, float soft = 1) => new(seat.Level, seat.Clip, seat.At, seat.At, SizeF.Empty, (radius, radius), (alpha, alpha), color, 0, Math.Max(1, soft));

    static void Ring(List<Ink> inks, Seat seat, float radius, float width, Color color, float alpha) =>
        Edge(inks, width, color, alpha, (color, width, alpha) => new(seat.Level, seat.Clip, seat.At, seat.At, SizeF.Empty, (radius, radius), (alpha, alpha), color, width));

    /// <summary>濃紺と白で縁取った線。明るい所でも暗い所でも見えるように。shape には、色・太さ・濃さを渡す。</summary>
    static void Edge(List<Ink> inks, float width, Color color, float alpha, Func<Color, float, float, Ink> shape)
    {
        inks.Add(shape(Navy, width + 2.6f, 0.65f * alpha));
        inks.Add(shape(White, width + 1, 0.85f * alpha));
        inks.Add(shape(color, width, alpha));
    }
}
