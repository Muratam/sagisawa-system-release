using System.Globalization;
using System.Runtime.InteropServices;
using Windows.Win32;
using Windows.Win32.Foundation;
using Windows.Win32.UI.Accessibility;
using static Windows.Win32.UI.Accessibility.UIA_PATTERN_ID;
using static Windows.Win32.UI.Accessibility.UIA_PROPERTY_ID;

namespace ComputerUse;

/// <summary>UI Automation で窓の部品を操作し、結果を確かめる。マウスとキーの入力は作らず、相手の窓を前面に出さない。</summary>
sealed partial class Elements
{
    const int Settle = 1500;  // 操作の後、変化が出るのを待つ時間（ミリ秒）
    const int Closing = 5000;  // 窓が閉じるのを待つ時間（ミリ秒）
    const int Brief = 1500;  // 比べるために一覧を作る時間（ミリ秒）
    const int Shown = 20;  // 変化として返す部品の数

    const uint Invalid = 0x80070057;  // E_INVALIDARG。値を受け付けないときのほか、アプリの処理の途中の失敗でも返る。

    /// <summary>close は部品ではなく窓を閉じる操作で、Desk.Close だけが頼む。</summary>
    public static readonly HashSet<string> Acts = ["invoke", "fill", "select", "check", "expand", "scroll", "close"];

    /// <summary>部品を 1 つ操作し、後の状態を返す。begin は、相手に送る直前に呼ぶ。</summary>
    public object Act(string operation, HWND window, Given given, Action begin)
    {
        Surface.Alive(window);
        if (!PInvoke.IsWindowEnabled(window))
            throw new Refused("modal");
        if (operation == "close")
            return Close(window, begin);
        return Ask(() =>
        {
            var frame = Surface.Frame(window);
            var part = Pick(operation, window, given, frame);
            var (run, reached) = Plan(operation, part, given, () => new { target = Give(window, part, frame), within = Within(operation, window, part, given, frame) });
            var others = Surface.Siblings(window);
            var (focus, above) = (Surface.Focus(), Surface.Above(window));
            // 押した結果は部品ごとに違うので、窓の中の前後を比べる。ほかの操作は、部品が頼んだ状態になったかで分かる。
            var before = reached is null ? Walk(automation.ElementFromHandleBuildCache(window, request), Brief, out var cut) is var all && !cut ? all : null : null;
            uint error = 0;
            if (run is not null)
            {
                if (Look(part.Element.BuildUpdatedCache(request)) is var now && now.Print != part.Print)  // 調べる間に、別の物に変わったかもしれない。
                    throw new Refused("changed", new { target = Give(window, now, frame) });
                begin();
                Show(operation, window, now, frame);
                error = Send(run);
                if (error == Invalid && operation == "fill" && Unchanged(part))
                    throw new Refused("rejected");
            }
            var (confirmed, target, changes) = Watch(window, part, frame, reached, before, others, error != 0);
            Surface.Settle(window, above);
            if (error != 0 && !confirmed)
                throw new Refused("uncertain", outcome: Outcome.Unknown);
            return new { confirmed, target, changes, front = Surface.Focus() is var held && held != focus && Surface.Same(held, window) };
        });
    }

    /// <summary>窓に、閉じるよう頼む。保存の確認などが出ると閉じないので、少し待ってから、見えなくなったかを返す。強制的には終わらせない。</summary>
    static object Close(HWND window, Action begin)
    {
        begin();
        if (!PInvoke.PostMessage(window, PInvoke.WM_CLOSE, 0, 0))
            throw new Refused("rejected");
        bool Open() => PInvoke.IsWindowVisible(window);
        for (var due = Environment.TickCount64 + Closing; Open() && PInvoke.IsWindowEnabled(window) && Environment.TickCount64 < due; Thread.Sleep(50)) ;
        return new { confirmed = !Open() };
    }

    /// <summary>操作する部品を決める。ref なら、会話に見せたときから変わっていないことを確かめる。名前は、似た名前の別の部品を操作しないように、全体が合うものだけにする。</summary>
    Part Pick(string operation, HWND window, Given given, Rectangle frame)
    {
        if (given.Text("ref") is { } reference)
        {
            var old = Find(window, reference);
            var now = Look(old.Element.BuildUpdatedCache(request));
            return now.Print == old.Print && (operation != "fill" || now.Value == old.Value) ? now : throw new Refused("changed", new { target = Give(window, now, frame) });
        }
        var found = Walk(automation.ElementFromHandleBuildCache(window, request), Long, out _).Where(each => each.Fits(given.Text("role"), given.Text("name"), given.Text("id"))).ToList();
        var exact = given.Text("name") is { } name ? found.Where(each => each.Name.Equals(name, StringComparison.CurrentCultureIgnoreCase)).ToList() : found;
        var able = exact.Where(each => Able(operation, each, given)).ToList();
        object Matches(List<Part> parts) => new { matches = parts.Take(10).Select(each => Give(window, each, frame)).ToList() };
        return able.Count > 1 ? throw new Refused("ambiguous", Matches(able)) : able.FirstOrDefault() ?? exact.FirstOrDefault() ?? throw new Refused("missing", Matches(found));
    }

    static bool Able(string operation, Part part, Given given) =>
        operation == "scroll" && given.Text("to") is null ? Property<bool>(part.Element, UIA_IsScrollItemPatternAvailablePropertyId) : part.Actions.Contains(operation);

    /// <summary>この部品を含み、頼まれた操作のできる、一番近い部品。名前がボタンではなく中の文字に付くアプリがある。</summary>
    Dictionary<string, object?>? Within(string operation, HWND window, Part part, Given given, Rectangle frame)
    {
        for (var at = Parent(part.Element); at is not null && Role(at) != "window"; at = Parent(at))
            if (Able(operation, new Part(at, 0), given))
                return Give(window, Look(at), frame);
        return null;
    }

    /// <summary>
    /// 相手に送る処理と、部品が頼んだ状態になったかの見分け方。すでにその状態なら、送る処理は null。
    /// 見分け方が null なら、部品だけでは分からない。できない操作は断る。
    /// </summary>
    static (Action? Run, Func<Part, bool>? Reached) Plan(string operation, Part part, Given given, Func<object> about)
    {
        var element = part.Element;
        T Pattern<T>(UIA_PATTERN_ID id) => (T)element.GetCurrentPattern(id);
        if (operation == "fill" && part.Secret)
            throw new Refused("secret");
        if (operation is "invoke" or "expand" && Fronting(element))
            throw new Refused("front");
        if (!Able(operation, part, given))
            throw new Refused("unsupported", about());
        if (!element.CachedIsEnabled)
            throw new Refused("disabled", about());
        switch (operation)
        {
            case "invoke":
                return (Pattern<IUIAutomationInvokePattern>(UIA_InvokePatternId).Invoke, null);
            case "fill" when Property<bool?>(element, UIA_ValueIsReadOnlyPropertyId) == false:
                var text = given.Text("value")!;
                return (() => Put(Pattern<IUIAutomationValuePattern>(UIA_ValuePatternId), text), now => Lines(now.Value) == Lines(text));
            case "fill":
                var (minimum, maximum) = (Property<double>(element, UIA_RangeValueMinimumPropertyId), Property<double>(element, UIA_RangeValueMaximumPropertyId));
                if (!double.TryParse(given.Text("value"), NumberStyles.Float, CultureInfo.InvariantCulture, out var number) || !(number >= minimum && number <= maximum))
                    throw new Refused("number", new { minimum, maximum });
                return (() => Pattern<IUIAutomationRangeValuePattern>(UIA_RangeValuePatternId).SetValue(number),
                        now => Math.Abs(Property<double>(now.Element, UIA_RangeValueValuePropertyId) - number) <= Math.Max(1, maximum - minimum) * 1e-6);
            case "select":
                var (item, how) = (Pattern<IUIAutomationSelectionItemPattern>(UIA_SelectionItemPatternId), given.Text("how") ?? "only");
                var already = Selected(part) == (how == "add");
                return (how == "only" ? item.Select : already ? null : how == "add" ? item.AddToSelection : item.RemoveFromSelection, now => Selected(now) == (how != "remove"));
            case "check":
                var state = given.Flag("checked", missing: true) ? ToggleState.ToggleState_On : ToggleState.ToggleState_Off;
                return (Checked(part) == state ? null : () => Turn(Pattern<IUIAutomationTogglePattern>(UIA_TogglePatternId), state), now => Checked(now) == state);
            case "expand":
                var open = given.Flag("expanded", missing: true);
                var fold = Pattern<IUIAutomationExpandCollapsePattern>(UIA_ExpandCollapsePatternId);
                return (Equals(part.State.GetValueOrDefault("expanded"), open) ? null : open ? fold.Expand : fold.Collapse, now => Equals(now.State.GetValueOrDefault("expanded"), open));
            case "scroll" when given.Text("to") is { } to:
                var sideways = to is "left" or "right";
                if (Property<bool?>(element, sideways ? UIA_ScrollHorizontallyScrollablePropertyId : UIA_ScrollVerticallyScrollablePropertyId) != true)
                    throw new Refused("unsupported", about());
                var was = Place(part);
                return (() => Move(Pattern<IUIAutomationScrollPattern>(UIA_ScrollPatternId), to), now => Place(now) != was);
            default:
                return (Pattern<IUIAutomationScrollItemPattern>(UIA_ScrollItemPatternId).ScrollIntoView, now => !now.Element.CachedIsOffscreen);
        }
    }

    /// <summary>部品が前の状態のままか。読めなければ、変わったかもしれない。</summary>
    bool Unchanged(Part part)
    {
        try
        {
            return new Part(part.Element.BuildUpdatedCache(request), 0).Same(part);
        }
        catch (Exception)
        {
            return false;
        }
    }

    static bool? Selected(Part part) => Property<bool?>(part.Element, UIA_SelectionItemIsSelectedPropertyId);
    static ToggleState? Checked(Part part) => (ToggleState?)Property<int?>(part.Element, UIA_ToggleToggleStatePropertyId);
    static (double?, double?) Place(Part part) => (Property<double?>(part.Element, UIA_ScrollHorizontalScrollPercentPropertyId), Property<double?>(part.Element, UIA_ScrollVerticalScrollPercentPropertyId));
    static string? Lines(string? text) => text?.Replace("\r\n", "\n").Replace('\r', '\n');

    static void Put(IUIAutomationValuePattern pattern, string text)
    {
        var copy = (BSTR)Marshal.StringToBSTR(text);
        try
        {
            pattern.SetValue(copy);
        }
        finally
        {
            Marshal.FreeBSTR(copy);
        }
    }

    /// <summary>切り替える。どちらでもない状態を挟む部品では、もう 1 回要る。</summary>
    static void Turn(IUIAutomationTogglePattern pattern, ToggleState wanted)
    {
        var before = pattern.CurrentToggleState;
        pattern.Toggle();
        try
        {
            if (pattern.CurrentToggleState is var now && now != before && now != wanted)
                pattern.Toggle();
        }
        catch (Exception) { }  // 1 回目は届いている。結果は Watch が確かめる。
    }

    static void Move(IUIAutomationScrollPattern pattern, string to)
    {
        const ScrollAmount none = ScrollAmount.ScrollAmount_NoAmount, back = ScrollAmount.ScrollAmount_LargeDecrement, on = ScrollAmount.ScrollAmount_LargeIncrement;
        const double same = -1;  // UIA_ScrollPatternNoScroll
        switch (to)
        {
            case "up": pattern.Scroll(none, back); break;
            case "down": pattern.Scroll(none, on); break;
            case "left": pattern.Scroll(back, none); break;
            case "right": pattern.Scroll(on, none); break;
            default: pattern.SetScrollPercent(same, to == "top" ? 0 : 100); break;
        }
    }

    /// <summary>
    /// 裏のままでは操作できず、窓を前面に出すかキーの入力を作ることになる部品か。Windows の標準のメニューと、窓の最小化・最大化のボタン。
    /// アプリの部品が自分で作るメニューには、WPF などの名前が付く。
    /// </summary>
    static bool Fronting(IUIAutomationElement element) =>
        Property<string>(element, UIA_FrameworkIdPropertyId) is null or "" or "Win32" && (Role(element) == "menu_item" || element.CachedAutomationId.ToString() is "Minimize-Restore" or "Maximize-Restore");

    /// <summary>
    /// 相手に送る。受け付けられたら 0、ほかはエラーの番号で、届いたか分からない。相手が受け付けずに断ったと分かるときだけ、していないものとして断る。
    /// 時間切れのほか、押した部品がその場でなくなったときや、アプリの処理が途中で失敗したときも、エラーになる。
    /// </summary>
    static uint Send(Action run)
    {
        try
        {
            run();
            return 0;
        }
        catch (Exception error)
        {
            return (uint)error.HResult switch
            {
                0x80040200 => throw new Refused("disabled"),  // UIA_E_ELEMENTNOTENABLED
                0x80040204 => throw new Refused("rejected"),  // UIA_E_NOTSUPPORTED
                var number => number,
            };
        }
    }

    /// <summary>
    /// 操作の後の様子を、頼んだ状態になるか、変化が出て落ち着くまで見る。もう送った後なので、確かめられなくても断らない。
    /// target は部品の今の状態で、なくなったか読めなければ null。changes は before との違いで、比べられなければ null。
    /// </summary>
    (bool Confirmed, object? Target, object? Changes) Watch(HWND window, Part part, Rectangle frame, Func<Part, bool>? reached, List<Part>? before, HashSet<nint> others, bool failed)
    {
        var due = Environment.TickCount64 + Settle;
        var confirmed = false;
        List<Part>? after = null;
        try
        {
            if (reached is not null)
                while (!(confirmed = reached(new Part(part.Element.BuildUpdatedCache(request), 0))) && Environment.TickCount64 < due)
                    Thread.Sleep(30);
            else
                // 一瞬だけ出た窓や、読みかけの一覧を変化と取り違えないように、2 回続けて見えた変化だけを認める。
                for (var (last, seen) = (before, false); ; last = after)
                {
                    Thread.Sleep(50);
                    if (confirmed = !PInvoke.IsWindow(window))
                        break;
                    var changed = !Surface.Siblings(window).SetEquals(others);
                    if (before is not null && !(changed && failed))  // 押した処理の中でダイアログを開くアプリは、閉じるまで返事をせず、部品も読めない。
                    {
                        after = Walk(automation.ElementFromHandleBuildCache(window, request), Brief, out var cut);
                        changed |= !cut && !Alike(before, after);
                    }
                    confirmed = changed && seen;
                    if (confirmed && (before is null || failed || Alike(last!, after!)) || Environment.TickCount64 >= due && (seen || !changed))
                        break;
                    seen = changed;
                }
        }
        catch (Exception error) when (error is not Refused)
        {
            confirmed |= !PInvoke.IsWindow(window) || reached is null && error is COMException gone && Gone(gone);
        }
        try
        {
            var changes = before is null || after is null ? null : Compare(window, frame, before, after);
            return (confirmed, Give(window, Look(part.Element.BuildUpdatedCache(request)), frame), changes);
        }
        catch (Exception)
        {
            return (confirmed, null, null);
        }
    }

    static bool Alike(List<Part> one, List<Part> other) => one.Count == other.Count && one.Zip(other).All(each => each.First.Key == each.Second.Key && each.First.Same(each.Second));

    object Compare(HWND window, Rectangle frame, List<Part> before, List<Part> after)
    {
        var old = before.DistinctBy(each => each.Key).ToDictionary(each => each.Key);
        var now = after.Select(each => each.Key).ToHashSet();
        var added = after.Where(each => !old.ContainsKey(each.Key)).ToList();
        var changed = after.Where(each => old.TryGetValue(each.Key, out var was) && !was.Same(each)).ToList();
        var removed = before.Where(each => !now.Contains(each.Key)).Select(each => refs.GetValueOrDefault(Named(window, each))).OfType<string>().ToList();
        return new
        {
            added = added.Take(Shown).Select(each => Give(window, each, frame)).ToList(), changed = changed.Take(Shown).Select(each => Give(window, each, frame)).ToList(),
            removed, more = Math.Max(0, added.Count - Shown) + Math.Max(0, changed.Count - Shown),
        };
    }
}
