using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;
using Windows.Win32.Foundation;
using Windows.Win32.UI.Accessibility;
using static Windows.Win32.UI.Accessibility.UIA_PROPERTY_ID;

namespace ComputerUse;

/// <summary>UI Automation で窓の部品を読む。ref は作業プロセスごとに違う文字で始まるので、作り直した後に前の ref が別の部品を指すことはない。</summary>
sealed partial class Elements
{
    const int Timeout = 2000;  // 1 回の問い合わせで相手を待つ時間（ミリ秒）
    const int Long = 8000;  // 一覧を作り続ける時間（ミリ秒）
    const int Most = 5000;  // 一覧で調べる部品の数
    const int Kept = 20000;  // 覚えておく部品の数。超えたら前の ref を無効にする。
    const int Short = 200;  // 一覧に入れる名前と値の文字数

    // 種類が入れ物なら、中を部品として読めたことにならない。
    static readonly HashSet<string> Holders = ["window", "pane", "custom", "group", "tab", "image"];

    static readonly UIA_PROPERTY_ID[] Wanted =
    [
        UIA_RuntimeIdPropertyId, UIA_ControlTypePropertyId, UIA_NamePropertyId, UIA_AutomationIdPropertyId, UIA_FrameworkIdPropertyId, UIA_BoundingRectanglePropertyId, UIA_IsEnabledPropertyId,
        UIA_HasKeyboardFocusPropertyId, UIA_IsOffscreenPropertyId, UIA_IsPasswordPropertyId, UIA_ValueValuePropertyId, UIA_ValueIsReadOnlyPropertyId,
        UIA_RangeValueValuePropertyId, UIA_RangeValueMinimumPropertyId, UIA_RangeValueMaximumPropertyId, UIA_RangeValueIsReadOnlyPropertyId, UIA_ToggleToggleStatePropertyId,
        UIA_SelectionItemIsSelectedPropertyId, UIA_ExpandCollapseExpandCollapseStatePropertyId, UIA_IsInvokePatternAvailablePropertyId, UIA_IsScrollItemPatternAvailablePropertyId,
        UIA_ScrollHorizontallyScrollablePropertyId, UIA_ScrollVerticallyScrollablePropertyId, UIA_ScrollHorizontalScrollPercentPropertyId, UIA_ScrollVerticalScrollPercentPropertyId,
        UIA_NativeWindowHandlePropertyId, UIA_ProcessIdPropertyId,
    ];

    /// <summary>会話に見せた部品。Print と Value は見せたときの中身で、操作の前に今と比べる。</summary>
    sealed record Seen(nint Window, IUIAutomationElement Element, string Print, string? Value);

    readonly Action<Mark> show;
    readonly IUIAutomation2 automation = (IUIAutomation2)new CUIAutomation8();
    readonly IUIAutomationCacheRequest request;
    readonly string prefix = string.Concat(Enumerable.Range(0, 3).Select(_ => (char)('a' + Random.Shared.Next(26))));
    readonly Dictionary<string, Seen> known = [];  // ref → 部品
    readonly Dictionary<string, string> refs = [];  // 窓と UI Automation の番号 → ref
    HashSet<nint> scope = [];  // 今調べてよい窓（Target.Scope）
    int count;  // これまでに付けた ref の数。忘れた ref の番号も使い回さない。

    /// <summary>show には、操作の位置と種類を渡す。</summary>
    public Elements(Action<Mark> show)
    {
        this.show = show;
        automation.AutoSetFocus = false;  // 既定では、部品を操作するときに相手の窓を前面に出す。
        automation.ConnectionTimeout = automation.TransactionTimeout = Timeout;
        request = automation.CreateCacheRequest();
        foreach (var each in Wanted)
            request.AddProperty(each);
    }

    /// <summary>これから触れる窓を決める。ほかの操作の前に呼ぶ。</summary>
    public void Aim(Target target)
    {
        scope = [.. target.Scope.Select(each => (nint)each)];
        var window = (HWND)(nint)target.Window;
        // 窓口は、関係の残らないメニューなどを、手前の窓が開いたとみなしている。後ろの窓が開いたのなら、担当が違う。
        if (target.From.Length > 0 && Sights.Loose(window) && Opener(window) is { } opener && !target.From.Contains((nint)opener))
            throw new Refused("window");
    }

    /// <summary>関係の残らないメニューなどを、実際に開いた窓。Windows の標準のメニューは Windows に尋ね、ほかは部品の親をたどる。途中のメニューは飛ばす。メニューのために隠し持つ窓が開いたことになっているアプリもあり、そのときも分からないので null。</summary>
    HWND? Opener(HWND window)
    {
        if (Surface.MenuOwner(window) is { IsNull: false } owner && Surface.Top(owner) is var first && Surface.Plain(first))
            return first;
        try
        {
            for (var at = automation.ElementFromHandleBuildCache(window, request); at is not null; at = automation.ControlViewWalker.GetParentElementBuildCache(at, request))
                if (at.CachedNativeWindowHandle is { IsNull: false } handle && Surface.Top(handle) is var top && top != window && !(Surface.Same(top, window) && Sights.Loose(top)))
                    return Surface.Same(top, window) && Surface.Plain(top) ? top : null;  // 画面全体まで来たら null
        }
        catch (Exception error) when (error is COMException or TimeoutException) { }
        return null;
    }

    /// <summary>部品の一覧。top があればその中だけ。role・name・id は、すべてに合うものに絞る。</summary>
    public object List(HWND window, string? top, string? role, string? name, string? id, int offset, int limit)
    {
        Surface.Alive(window);
        var frame = Surface.Frame(window);
        return Ask(() =>
        {
            var start = top is null ? automation.ElementFromHandleBuildCache(window, request) : Inside(Find(window, top).Element.BuildUpdatedCache(request));
            Trim();
            var holder = top is null ? null : Holder(start);
            var found = Walk(holder?.Element ?? start, Long, out var cut, holder?.Row ?? false);
            if (top is not null)  // 行の途中からなら、見分けるために行の全体を調べてある。
            {
                var first = Index(found, start);
                found = [.. found.Skip(first).TakeWhile((each, index) => index == 0 || each.Depth > found[first].Depth)];
            }
            var matches = found.Where(each => each.Fits(role, name, id)).ToList();
            var all = top is null && role is null && name is null && id is null;
            var covered = Covered(found, frame);
            return new
            {
                elements = matches.Skip(offset).Take(limit).Select(each =>
                {
                    var entry = Give(window, each, frame);
                    entry["depth"] = each.Depth - found[0].Depth;
                    return entry;
                }).ToList(),
                total = matches.Count, next = offset + limit < matches.Count ? offset + limit : (int?)null,
                cut, unread = all && !cut && Surface.Hidden(window) is null ? Unread(frame.Size, covered) : null,
            };
        });
    }

    /// <summary>窓の全体から、role・name・id のすべてに合う部品を探す。</summary>
    public object Search(HWND window, string? role, string? name, string? id, int offset, int limit)
    {
        Surface.Alive(window);
        return Ask(() =>
        {
            Trim();
            var found = Walk(automation.ElementFromHandleBuildCache(window, request), Long, out var cut).Where(each => each.Fits(role, name, id)).ToList();
            var frame = Surface.Frame(window);
            return new { matches = found.Skip(offset).Take(limit).Select(each => Give(window, each, frame)).ToList(), total = found.Count, next = offset + limit < found.Count ? offset + limit : (int?)null, cut };
        });
    }

    /// <summary>条件がそろうまで、time ミリ秒を上限に待つ。visible・hidden・enabled は部品の条件で、still は窓の画像の変化が止まること。</summary>
    public object Wait(HWND window, string until, string? role, string? name, string? id, int time)
    {
        const int Pause = 200;  // 調べ直す間隔（ミリ秒）
        if (until == "still")
            return Capture.Settled(window, time) ? new { } : throw new Refused("timeout");
        Trim();
        for (var clock = Stopwatch.StartNew(); ; Thread.Sleep(Pause))
        {
            try
            {
                Surface.Alive(window);
                var met = Ask(() =>
                {
                    var found = Walk(automation.ElementFromHandleBuildCache(window, request), Long, out var cut).Where(each => each.Fits(role, name, id) && !each.Element.CachedIsOffscreen).ToList();
                    if (until == "hidden")
                        return (Met: found.Count == 0 && !cut, Part: null);  // 途中までしか調べていなければ、ないとは言えない。
                    var part = found.FirstOrDefault(each => until == "visible" || each.Element.CachedIsEnabled);
                    return (Met: part is not null, Part: part);
                });
                if (met.Met)
                    return new { target = met.Part is { } part ? Give(window, part, Surface.Frame(window)) : null };
            }
            catch (Refused refused) when (refused.Message is "stale" or "hung") { }  // 読む間に画面が替わったか、アプリが処理中で答えない。
            if (clock.ElapsedMilliseconds >= time)
                throw new Refused("timeout");
        }
    }

    /// <summary>覚えた部品が増えすぎたら、前の ref を無効にする。</summary>
    void Trim()
    {
        if (known.Count <= Kept)
            return;
        known.Clear();
        refs.Clear();
    }

    /// <summary>1 つの部品の、今の状態と値の全文。</summary>
    public object Read(HWND window, string reference, int offset, int limit)
    {
        Surface.Alive(window);
        return Ask(() =>
        {
            var part = Look(Find(window, reference).Element.BuildUpdatedCache(request));
            var entry = Give(window, part, Surface.Frame(window));
            var text = part.Secret ? "" : Full(part.Element, offset + limit + 1);
            entry["value"] = part.Secret ? null : text[Math.Min(offset, text.Length)..Math.Min(offset + limit, text.Length)];
            entry["next"] = text.Length > offset + limit ? offset + limit : null;
            return entry;
        });
    }

    static string Full(IUIAutomationElement element, int size)
    {
        if (Property<string>(element, UIA_ValueValuePropertyId) is { } value)
            return value;
        if (element.GetCurrentPattern(UIA_PATTERN_ID.UIA_TextPatternId) is IUIAutomationTextPattern pattern)
            return pattern.DocumentRange.GetText(size).ToString();
        return Property<double?>(element, UIA_RangeValueValuePropertyId)?.ToString() ?? "";
    }

    Seen Find(HWND window, string reference) => known.TryGetValue(reference, out var found) && found.Window == window ? found : throw new Refused("stale");

    /// <summary>top とその中の部品を、上から順に並べる。時間か数で打ち切ったら cut。row は、top が一覧の行か。</summary>
    List<Part> Walk(IUIAutomationElement top, int time, out bool cut, bool row = false)
    {
        var clock = Stopwatch.StartNew();
        var found = new List<Part>();
        var keys = new HashSet<string>();
        var ended = false;
        void Visit(IUIAutomationElement element, int depth, Part? outer)
        {
            var part = new Part(element, depth, outer, row && depth == 0);
            if (!keys.Add(part.Key) && part.Key != "")  // 開いたコンボボックスなどで、同じ部品が何度も返ることがある。
                return;
            found.Add(part);
            IUIAutomationElementArray? children;
            try
            {
                children = element.FindAllBuildCache(TreeScope.TreeScope_Children, automation.ControlViewCondition, request);
            }
            catch (COMException error) when (Gone(error) && depth > 0)
            {
                return;  // 読む間になくなった。
            }
            var all = Enumerable.Range(0, children?.Length ?? 0).Select(index => children!.GetElement(index)).Where(each => each is not null).ToList();  // 閉じる途中の一覧などでは、null が返ることがある。
            var near = all.Where(each => Within(each, element)).ToList();
            foreach (var child in near)
            {
                if (ended = ended || found.Count >= Most || clock.ElapsedMilliseconds > time)
                    return;
                if (near.Count == all.Count || Belongs(child))  // 外の物が混ざる並びは、中の物も本当の親をたどって確かめる。
                    Visit(child, depth + 1, part);
            }
        }
        Visit(top, 0, null);
        cut = ended;
        return found;
    }

    /// <summary>1 つの部品の今の姿。Walk で見つけたときと同じ中身で比べられるように、属する行やボタンの全体を調べる。</summary>
    Part Look(IUIAutomationElement element) => Holder(Inside(element)) is not { } holder ? new Part(element, 0) : Walk(holder.Element, Long, out _, holder.Row) is var found ? found[Index(found, element)] : null!;

    static int Index(List<Part> found, IUIAutomationElement element) => found.FindIndex(each => each.Key == Part.KeyOf(element)) is >= 0 and var index ? index : throw new Refused("stale");

    /// <summary>部品が属する、一番近い一覧の行。行の中になければ、一番近いボタンなど（自身を含む）。どちらもなければ null。</summary>
    (IUIAutomationElement Element, bool Row)? Holder(IUIAutomationElement element)
    {
        var chain = new Stack<IUIAutomationElement>();
        for (var at = element; at is not null && Role(at) != "window"; at = Parent(at))
            chain.Push(at);
        (IUIAutomationElement Element, bool Row)? holder = null;
        string? outer = null;
        foreach (var at in chain)  // 外から順に、Part を作るときと同じ決め方で。
        {
            var role = Role(at);
            if (Part.Starts(role, outer, holder is { Row: true }))
                holder = (at, true);
            else if (Part.Lone.Contains(role) && holder is not { Row: true })
                holder = (at, false);
            outer = role;
        }
        return holder;
    }

    /// <summary>一つ外の部品。調べてよい窓の外なら null。</summary>
    IUIAutomationElement? Parent(IUIAutomationElement element) => automation.ControlViewWalker.GetParentElementBuildCache(element, request) is { } parent && Within(parent, element) ? parent : null;

    /// <summary>
    /// element が、調べてよい窓の中の部品か。next は、すでに確かめた隣（一つ外か中）の部品。
    /// 開いたコンボボックスの一覧などからは、画面全体と、許可していないアプリの窓へもたどれる。窓を持つ部品は、その窓で決める。持たない部品は、隣と同じプロセスのものだけにする。
    /// </summary>
    bool Within(IUIAutomationElement element, IUIAutomationElement next) =>
        element.CachedNativeWindowHandle is { IsNull: false } handle ? scope.Contains(Surface.Top(handle)) || Belongs(element) : element.CachedProcessId is var process && process != 0 && process == next.CachedProcessId;

    /// <summary>
    /// 親をたどって、調べてよい窓に着くか。途中で通ってよいのは、同じプロセスの窓だけ。裏で開いた WinForms のメニューのように、開いた窓との関係が Windows に残らず、部品の親だけに出るものがある。
    /// 同じアプリの別の窓は、親が画面全体なので外れる。
    /// </summary>
    bool Belongs(IUIAutomationElement element)
    {
        for (var at = element; at is not null; at = automation.ControlViewWalker.GetParentElementBuildCache(at, request))
            if (at.CachedNativeWindowHandle is { IsNull: false } handle)
            {
                if (scope.Contains(Surface.Top(handle)))
                    return true;
                if (!scope.Any(each => Surface.Same(handle, (HWND)each)))
                    return false;
            }
        return false;
    }

    /// <summary>前に見せた部品や、アプリが答えた部品など、窓からたどっていないものを使う前に確かめる。</summary>
    IUIAutomationElement Inside(IUIAutomationElement element) => Belongs(element) ? element : throw new Refused("stale");

    static string Named(HWND window, Part part) => $"{(nint)window} {part.Key}";

    /// <summary>会話に返す形。返したものは、後で ref で指定できる。</summary>
    Dictionary<string, object?> Give(HWND window, Part part, Rectangle frame)
    {
        if (!refs.TryGetValue(Named(window, part), out var reference))
            refs[Named(window, part)] = reference = $"{prefix}{++count}";
        known[reference] = new(window, part.Element, part.Print, part.Value);
        var entry = new Dictionary<string, object?>(part.State) { ["ref"] = reference };
        if (part.Element.CachedHasKeyboardFocus)
            entry["focused"] = true;
        if (part.Element.CachedIsOffscreen)
            entry["offscreen"] = true;
        if (part.Actions.Count > 0)
            entry["actions"] = part.Actions;
        if (part.Place(frame) is { IsEmpty: false } place)
            (entry["x"], entry["y"], entry["width"], entry["height"]) = (place.X, place.Y, place.Width, place.Height);
        return entry;
    }

    static string? Cut(string? text) => text?.Length > Short ? text[..Short] + "…" : text;

    static string Role(IUIAutomationElement element) =>
        Words().Replace(element.CachedControlType.ToString().Replace("UIA_", "").Replace("ControlTypeId", ""), "_").ToLowerInvariant();

    [GeneratedRegex("(?<=[a-z])(?=[A-Z])")]
    private static partial Regex Words();

    /// <summary>部品が対応していない項目なら null。</summary>
    static T? Property<T>(IUIAutomationElement element, UIA_PROPERTY_ID property) => element.GetCachedPropertyValueEx(property, true) is T value ? value : default;

    /// <summary>部品として読めた範囲。</summary>
    static List<Rectangle> Covered(List<Part> found, Rectangle frame) => [.. found.Where(each => !each.Element.CachedIsOffscreen && !Holders.Contains(each.Role)).Select(each => each.Place(frame))];

    /// <summary>部品として読めなかった、広い範囲。独自に描かれた面か、何もない所で、UI Automation では区別できない。広い順に 3 つまで。</summary>
    static List<object> Unread(Size size, List<Rectangle> covered)
    {
        const int cell = 8;
        var (columns, rows) = (size.Width / cell, size.Height / cell);
        var filled = new bool[columns, rows];
        foreach (var each in covered)
            for (var x = Math.Max(0, each.Left / cell); x < Math.Min(columns, (each.Right + cell - 1) / cell); x++)
                for (var y = Math.Max(0, each.Top / cell); y < Math.Min(rows, (each.Bottom + cell - 1) / cell); y++)
                    filled[x, y] = true;
        var found = new List<object>();
        while (found.Count < 3)
        {
            var best = Largest(filled, columns, rows);
            if (best.Width * best.Height * 20 < columns * rows)  // 窓の 5% より狭ければ、余白とみなす。
                break;
            found.Add(new { x = best.X * cell, y = best.Y * cell, width = best.Width * cell, height = best.Height * cell });
            for (var x = best.Left; x < best.Right; x++)
                for (var y = best.Top; y < best.Bottom; y++)
                    filled[x, y] = true;
        }
        return found;
    }

    /// <summary>空いている升だけの、一番大きい長方形。</summary>
    static Rectangle Largest(bool[,] filled, int columns, int rows)
    {
        var best = Rectangle.Empty;
        var heights = new int[columns];
        for (var y = 0; y < rows; y++)
            for (var x = 0; x < columns; x++)
            {
                heights[x] = filled[x, y] ? 0 : heights[x] + 1;
                for (int left = x, height = heights[x]; left >= 0 && height > 0; height = --left >= 0 ? Math.Min(height, heights[left]) : 0)
                    if ((x - left + 1) * height > best.Width * best.Height)
                        best = new Rectangle(left, y - height + 1, x - left + 1, height);
            }
        return best;
    }

    static bool Gone(COMException error) => (uint)error.HResult == 0x80040201;  // UIA_E_ELEMENTNOTAVAILABLE

    static T Ask<T>(Func<T> work)
    {
        try
        {
            return work();
        }
        catch (COMException error) when (Gone(error))
        {
            throw new Refused("stale");
        }
        catch (COMException error) when ((uint)error.HResult == 0x80131505)  // UIA_E_TIMEOUT
        {
            throw new Refused("hung");
        }
        catch (TimeoutException)  // 同じ番号が、.NET ではこの例外になることがある。
        {
            throw new Refused("hung");
        }
    }
}
