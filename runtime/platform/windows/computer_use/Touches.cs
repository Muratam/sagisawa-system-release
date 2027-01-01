using System.Runtime.InteropServices;
using Windows.Win32;
using Windows.Win32.Foundation;
using Windows.Win32.UI.Input.KeyboardAndMouse;
using Windows.Win32.UI.WindowsAndMessaging;
using static Windows.Win32.UI.Accessibility.UIA_PROPERTY_ID;

namespace ComputerUse;

/// <summary>裏の画面の窓を、マウスとキーの実入力で操作し、結果を確かめる。送る直前に、入力の届く先が担当の窓かを確かめる。</summary>
sealed partial class Elements
{
    const int Hover = 600;  // マウスを載せた後や窓を前に出した後に、見た目が落ち着くのを待つ時間（ミリ秒）
    const int Calm = 150;  // 変化がこれだけ止まれば、落ち着いたとみなす。

    public static readonly HashSet<string> Touches = ["click", "drag", "wheel", "key", "type", "front"];

    static readonly HashSet<string> Editors = ["edit", "document", "combo_box", "spinner"];

    /// <summary>approved と begin は Act と同じ。実入力は、本人の画面では Input が断る。</summary>
    public object Touch(string operation, HWND window, Given given, string? approved, Action begin)
    {
        Input.Ready(given.Number("timeout_ms", 0));
        if (!Input.Release())
            throw new Refused("blocked");
        Surface.Alive(window);
        if (operation == "front")
        {
            Surface.Raise(window);
            return new { confirmed = Surface.Front(window) };
        }
        if (!PInvoke.IsWindowEnabled(window))
            throw new Refused("modal");
        return Ask(() => Touched(operation, window, given, approved, begin));
    }

    object Touched(string operation, HWND window, Given given, string? approved, Action begin)
    {
        var keys = operation == "key" ? Keys.Read(given.Text("key")!) : null;
        var typing = operation is "key" or "type";
        var inside = typing ? [] : operation == "drag" ? new[] { given.Point(), given.Point("to") } : [given.Point()];
        bool Reaches() => typing ? Surface.Front(window) && scope.Contains(Surface.Top(Surface.Focus())) : inside.All(each => Surface.At(OnScreen(each)) == window);
        Point OnScreen(Point point) => point + (Size)Surface.Frame(window).Location;
        void Reach()
        {
            if (!Reaches())
                throw new Refused("covered", new { by = typing ? null : inside.Select(each => Surface.At(OnScreen(each))).Where(each => each != window).Select(Surface.App).FirstOrDefault() });
        }

        if (!Reaches())
        {
            Surface.Raise(window);
            for (var due = Environment.TickCount64 + Hover; !Reaches() && Environment.TickCount64 < due; Thread.Sleep(30)) ;
        }
        var frame = Surface.Frame(window);
        if (inside.Any(each => !new Rectangle(Point.Empty, frame.Size).Contains(each)))
            throw new Refused("outside", new { width = frame.Width, height = frame.Height });
        if (inside.Any(each => !SystemInformation.VirtualScreen.Contains(OnScreen(each))))  // 窓が画面からはみ出している。マウスは端で止まる。
            throw new Refused("moved");
        Reach();

        Part Aimed() => typing ? Focused(window) : Under(OnScreen(inside[0]));
        var part = Aimed();
        if (operation == "type" && part.Secret || keys is { Control: false, Alt: false, Last.Length: 1 } && part.Secret)
            throw new Refused("secret");
        if (operation == "type" && (Part.Lone.Contains(part.Role) || Menus(window).Count > 0))  // ボタンやメニューでは、空白やアクセスキーが押す操作になる。
            throw new Refused("typing", new { target = Give(window, part, frame) });
        if (Judge(operation, window, part, given, keys, operation == "drag" ? Under(OnScreen(inside[1])) : null) is { } important && important.Print != approved)
            throw new Refused("confirm", important);

        var area = operation == "wheel" || Holders.Contains(part.Role) ? null : Visible(part, frame);  // 入れ物は、狙った物を表さない。
        void Show(Gesture gesture, Point? at = null) =>  // ドラッグで動かす間は、始めの物の枠を保たない。
            show(new(window, gesture, at - (Size)Surface.Frame(window).Location, gesture is Gesture.Drag or Gesture.Drop or Gesture.Cancel ? null : area, given.Number("count", 1)));

        using var shield = new Shield();  // 位置を確かめる前から、離し終えるまで。
        if (!Input.Release())  // 本人が押している途中なら、離したことにする。ここからは本人の入力が入らないので、押したままにならない。
            throw new Refused("blocked");
        using var film = Film.Open(window, given.Area("area"));
        var others = Surface.Siblings(window);
        if (!typing)
        {
            Input.Move(OnScreen(inside[0]));
            Show(Gesture.Move, OnScreen(inside[0]));
        }
        for (var due = Environment.TickCount64 + Hover; film?.Still(Calm) == false && Environment.TickCount64 < due; Thread.Sleep(20)) ;
        var before = Walk(automation.ElementFromHandleBuildCache(window, request), Brief, out var cut);
        // 調べる間に、別の窓が重なったか、別の物に変わったかもしれない。
        Reach();
        if (Aimed() is var now && (now.Key, now.Print) != (part.Key, part.Print))
            throw new Refused("changed", new { target = Give(window, now, frame) });
        if (!shield.Intact || !typing && !Input.Placed(OnScreen(inside[0])))
            throw new Refused("moved");
        film?.Mark();
        Point[] points = [.. inside.Select(OnScreen)];
        var (sent, free) = (Input.Sent, false);
        begin();
        try
        {
            Send(operation, window, given, keys, points, () => shield.Intact && Reaches(), Show);
        }
        catch (Refused refused) when (Input.Sent > sent)
        {
            throw new Refused(refused.Message, refused.More, Outcome.Unknown);
        }
        finally
        {
            free = Input.Release();
        }
        if (!free)  // 離したことが届いていない。離せるまで、操作役が次を通さない。
            throw new Refused("blocked", outcome: Outcome.Unknown);
        if (!shield.Intact || shield.Missed)  // 防げていなかった。別の所を押したか、本人の入力が混ざったかもしれない。
            throw new Refused("moved", outcome: Outcome.Unknown);
        var strayed = !typing && (shield.Slipped || !Input.Placed(points[^1]));  // 狙った所を押した後に、カーソルが動いた。つまみを引く間、カーソルを元の位置に戻すアプリもある。
        shield.Dispose();  // 結果を見る間は、本人が動かせる。
        return Follow(window, part, frame, cut ? null : before, others, film, given.Area("area") is not null, strayed);
    }

    static void Send(string operation, HWND window, Given given, Keys? keys, Point[] points, Func<bool> reaches, Action<Gesture, Point?> show)
    {
        var held = Keys.Hold(given.List("hold"));
        switch (operation)
        {
            case "click":
                Input.Down(held);
                var right = given.Text("button") == "right";
                show(right ? Gesture.Right : Gesture.Click, points[0]);
                for (var left = given.Number("count", 1); left > 0; left--)
                {
                    Input.Button(points[0], right, up: false);
                    Thread.Sleep(20);
                    Input.Button(points[0], right, up: true);
                    Thread.Sleep(20);
                }
                break;
            case "drag":
                Input.Down(held);
                Input.Button(points[0], right: false, up: false);
                show(Gesture.Press, points[0]);
                Thread.Sleep(60);
                var (from, to) = (points[0], points[1]);
                var steps = Math.Clamp((Math.Abs(to.X - from.X) + Math.Abs(to.Y - from.Y)) / 12, 8, 60);
                for (var step = 1; step <= steps; step++, Thread.Sleep(10))
                {
                    var at = new Point(from.X + (to.X - from.X) * step / steps, from.Y + (to.Y - from.Y) * step / steps);
                    Input.Move(at);
                    show(Gesture.Drag, at);
                }
                Thread.Sleep(60);
                if (!reaches())  // 動かす間に別の窓が出た。そこに落とさないように、取り消してから離す。
                {
                    if (Surface.Front(window))  // 割り込んだ窓が前面なら、キーはそこに届いてしまう。
                        Input.Down(VIRTUAL_KEY.VK_ESCAPE);
                    show(Gesture.Cancel, to);
                    throw new Refused("covered", new { by = (string?)null });
                }
                Input.Button(to, right: false, up: true);
                show(Gesture.Drop, to);
                break;
            case "wheel":
                var way = given.Text("to")!;
                Input.Down(held);
                Input.Wheel(points[0], given.Number("amount", 3) * (way is "up" or "right" ? 1 : -1), way is "left" or "right");
                break;
            case "key":
                show(Gesture.Enter, null);
                Input.Down(keys!.All);
                break;
            default:
                foreach (var piece in given.Text("text")!.Chunk(20))
                {
                    if (!reaches())
                        throw new Refused("covered", new { by = (string?)null });
                    show(Gesture.Enter, null);
                    Input.Type(new(piece));
                    Thread.Sleep(5);
                }
                break;
        }
    }

    /// <summary>送った後の様子を、変化が出て落ち着くまで見る。確かめられなくても断らない。only なら、比べる範囲の画像だけで決める。</summary>
    object Follow(HWND window, Part part, Rectangle frame, List<Part>? before, HashSet<nint> others, Film? film, bool only, bool strayed)
    {
        Rectangle? image = null;
        List<Part>? after = null;
        var (seen, gone) = (false, false);  // seen は、前の回に変化が見えたか。
        var changed = false;
        try
        {
            // 一瞬だけの変化を取り違えないように、2 回続けて見えた変化だけを認める。
            for (var (last, due) = (before, Environment.TickCount64 + Settle); ; last = after ?? last)
            {
                Thread.Sleep(50);
                if (gone = !PInvoke.IsWindow(window) || !PInvoke.IsWindowVisible(window))
                    break;
                var now = !only && !Surface.Siblings(window).SetEquals(others);
                image = film?.Changed();
                if (before is not null)
                {
                    after = Walk(automation.ElementFromHandleBuildCache(window, request), Brief, out var cut);
                    now |= !only && !cut && !Alike(before, after);
                }
                now |= image is not null;
                changed = now && seen;
                if (changed && film?.Still(Calm) != false && (after is null || Alike(last!, after)) || Environment.TickCount64 >= due && (seen || !now))
                    break;
                seen = now;
            }
        }
        catch (Exception error) when (error is not Refused)
        {
            gone = !PInvoke.IsWindow(window);
        }
        object? target = null, changes = null;
        try
        {
            changes = before is null || after is null ? null : Compare(window, frame, before, after);
            target = Give(window, Look(part.Element.BuildUpdatedCache(request)), frame);
        }
        catch (Exception) { }  // なくなったか、読めない。
        return new
        {
            confirmed = changed || gone, strayed, target, changes,
            difference = changed && image is { } area ? new { x = area.X, y = area.Y, width = area.Width, height = area.Height } : null,
        };
    }

    /// <summary>画面の上の点にある部品。文字や絵がボタンの中にあれば、そのボタン。</summary>
    Part Under(Point point)
    {
        var found = automation.ElementFromPointBuildCache(point, request);
        if (!Belongs(found))  // 調べる間に、別の窓が重なった。
            throw new Refused("covered", new { by = (string?)null });
        for (var at = found; at is not null && Role(at) != "window"; at = Parent(at))
            if (Part.Lone.Contains(Role(at)))
                return Look(at);
        return Look(found);
    }

    /// <summary>キーの届く部品。分からなければ、窓そのもの。</summary>
    Part Focused(HWND window)
    {
        var found = automation.GetFocusedElementBuildCache(request);
        return found is not null && Belongs(found) ? Look(found) : new Part(automation.ElementFromHandleBuildCache(window, request), 0);
    }

    /// <summary>
    /// 実入力のうち、本人に確かめる操作なら、その内容。クリックは、そこにある部品の文で、キーは、フォーカスのある部品とキーの意味で決める。
    /// 独自に描かれた面には部品も文もないので、見分けられない。drop は、ドラッグで離す所の部品。
    /// </summary>
    Important? Judge(string operation, HWND window, Part part, Given given, Keys? keys, Part? drop)
    {
        switch (operation)
        {
            case "click" when given.Text("button") == "right":  // メニューを開くだけ
            case "wheel":
                return null;
            case "type":
                return Editors.Contains(part.Role) ? null : Lettered(operation, window, given, given.Text("text")!, []);
            case "drag" when Outward(drop!).FirstOrDefault(Dire) is { } place:
                return Weigh(operation, window, part, given, $"→ {place}");
            case "click" or "drag":
                // 欄に入る、一覧の行を選ぶ、入れ物の余白を押す、だけでは決まらない。行の中のボタンのようなセルは見る。
                var plain = Editors.Contains(part.Role) || part.Role is "window" or "pane" or "group" || part.Holder is { Row: true } && !Part.Lone.Contains(part.Role) && (part.Row || !part.Actions.Contains("press"));
                return plain ? null : Weigh(operation, window, part, given);
        }
        // メニューが開いていれば、フォーカスが欄に残っていても、キーはメニューに効く。
        var menu = Menus(window);
        part = menu.FirstOrDefault(each => each.Element.CachedHasKeyboardFocus) ?? part;
        List<Part> All() => [.. menu, .. Walk(automation.ElementFromHandleBuildCache(window, request), Brief, out _)];
        var (name, lone, editing) = (keys!.ToString(), Part.Lone.Contains(part.Role), menu.Count == 0 && Editors.Contains(part.Role));
        if (keys is { Key: VIRTUAL_KEY.VK_S, Control: true, Shift: false, Alt: false })
            return Weigh(operation, window, part, given, $"{name}{Texts.Saves}");
        if (keys.Key == VIRTUAL_KEY.VK_RETURN && keys.Control)  // 送信に使うアプリが多い。
            return Weigh(operation, window, part, given, name);
        if (keys.Key == VIRTUAL_KEY.VK_DELETE && (part.Holder is { Row: true } || part.Role is "list" or "tree" or "data_grid" or "table"))
            return Weigh(operation, window, part, given, name);
        if (keys.Key is VIRTUAL_KEY.VK_RETURN or VIRTUAL_KEY.VK_SPACE && lone)
            return Weigh(operation, window, part, given);
        if (keys.Key == VIRTUAL_KEY.VK_RETURN && All() is var all)
        {
            const int Default = 0x100;  // STATE_SYSTEM_DEFAULT。Enter で押されるボタン
            if (all.FirstOrDefault(each => each.Role == "button" && (Property<int>(each.Element, UIA_LegacyIAccessibleStatePropertyId) & Default) != 0) is { } usual)
                return Weigh(operation, window, usual, given);
            // 文を入れた欄やダイアログでの Enter は、送信などのことがある。そのボタンがある窓なら尋ねる。
            var ready = editing ? part.Value is { Length: > 0 } : part.Role is "window" or "pane" or "custom" && !PInvoke.GetWindow(window, GET_WINDOW_CMD.GW_OWNER).IsNull;
            return ready && !keys.Shift && all.FirstOrDefault(each => each.Role is "button" or "split_button" && Dire(each.Name)) is { } button
                ? Weigh(operation, window, part, given, $"{name}（{button.Name}）") : null;
        }
        // 「はい(Y)」のような、文字で押せる部品
        return keys is { Control: false, Last.Length: 1 } && (keys.Alt || !editing) ? Lettered(operation, window, given, keys.Last, menu) : null;
    }

    /// <summary>「はい(Y)」のように、letters のどれかの文字で押せる部品のうち、確かめるもの。</summary>
    Important? Lettered(string operation, HWND window, Given given, string letters, List<Part> menu) =>
        menu.Concat(Walk(automation.ElementFromHandleBuildCache(window, request), Brief, out _))
            .Where(each => Part.Lone.Contains(each.Role) && Property<string>(each.Element, UIA_AccessKeyPropertyId)?.Split('+', ',', ' ')[^1] is { Length: 1 } key && letters.Contains(key, StringComparison.OrdinalIgnoreCase))
            .Select(each => Weigh(operation, window, each, given)).FirstOrDefault(each => each is not null);

    /// <summary>窓から開いているメニューの部品。開いていなければ空。WinForms のメニューには持ち主が付くので、タイトルバーのない窓も調べる。</summary>
    List<Part> Menus(HWND window) =>
        [.. Surface.Siblings(window).Select(each => (HWND)each).Where(each => each != window && scope.Contains(each) && (Sights.Loose(each) || Surface.Bare(each)))
            .Select(each => Walk(automation.ElementFromHandleBuildCache(each, request), Brief, out _)).Where(each => each.Any(part => part.Role == "menu_item")).SelectMany(each => each)];

    /// <summary>部品と、それを囲むものの名前。広い入れ物の名前は、そこを表さないので、近い 3 つまで。</summary>
    List<string> Outward(Part part)
    {
        var names = new List<string> { part.Name };
        for (var at = Parent(part.Element); at is not null && Role(at) != "window" && names.Count < 4; at = Parent(at))
            names.Add(at.CachedName.ToString());
        return names;
    }
}
