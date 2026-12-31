using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using Windows.Win32;
using Windows.Win32.Foundation;
using Windows.Win32.UI.Accessibility;
using Windows.Win32.UI.WindowsAndMessaging;
using static Windows.Win32.UI.Accessibility.UIA_PROPERTY_ID;

namespace ComputerUse;

/// <summary>入力欄。秘密の欄の Value は *** だけ。</summary>
sealed record Field(string Name, string Value);

/// <summary>
/// 本人に確かめる操作。Detail は選び方や、入れるか外すか。Final は取り消せないおそれが強いもの。Omitted は省いた欄の数、Cut は窓が大きくて読み切れなかったか。
/// Print は、省いた分も含む内容のハッシュ。答えた後に、部品・入力・周りの文が変わっていないかを確かめる。
/// </summary>
sealed record Important(string Operation, string Detail, string Name, bool Final, string Title, List<Field> Fields, int Omitted, string Text, bool Cut, string Print);

/// <summary>送信・購入・削除・上書きなど、取り消せない操作の見分け方。語で見るので、見逃すことも、余計に尋ねることもある。</summary>
sealed partial class Elements
{
    const int Whole = 4000;  // 周りと、開いた元の窓を調べる時間の合計（ミリ秒）
    const int Around = 3000;  // 周りを調べる時間（ミリ秒）。打ち切ると照合する内容が変わりやすいので、1 つの処理の期限（Worker.cs）に収まる範囲で長くする。
    const int Listed = 30;  // 本人に見せる欄の数
    const int Picked = 30;  // 1 つの一覧で、選ばれた項目を読む数。時間で打ち切ると、照合する内容がそのたびに変わる。

    const string Japanese = "送信|投稿|公開|購入|注文|決済|支払い?|申し?込み?|予約|確定|送金|振込|置き?換え|置換";
    const string JapaneseFinal = "削除|消去|解約|退会|破棄|初期化|上書き|空にする|[ゴご][ミみ]箱|保存しない|保存せず";
    const string English = "submit|send|post|publish|buy|purchase|order|pay|check ?out|book|reserve|confirm|replace";
    const string EnglishFinal = "delete|remove|erase|unsubscribe|deactivate|trash|discard|overwrite|don['’]?t save|do not save";

    // 動作の語が、見るものの名前の一部になっている形。「送信一覧」「注文の履歴」「投稿を検索」など
    [GeneratedRegex($"({Japanese})((の|内容|状況|結果|データ|情報|件数)*(履歴|一覧|検索)|を検索)")] private static partial Regex Title();
    // 「status」などがあっても、動作を表すとみなす語。order・book・purchase・post は、Order history のように名詞でも使う。
    [GeneratedRegex("\\b(submit|send|publish|buy|pay|check ?out|reserve|confirm|replace)\\b|^post\\b", RegexOptions.IgnoreCase)] private static partial Regex Verb();
    [GeneratedRegex(Japanese)] private static partial Regex Word();
    [GeneratedRegex($"{JapaneseFinal}|\\b({EnglishFinal})\\b", RegexOptions.IgnoreCase)] private static partial Regex Loss();
    [GeneratedRegex($"{Japanese}|\\b({English})\\b|^(すべて|全て)?保存(する)?$|^save( all)?$", RegexOptions.IgnoreCase)] private static partial Regex Deed();
    [GeneratedRegex("履歴|一覧|検索|\\b(history|search|status|details?)\\b", RegexOptions.IgnoreCase)] private static partial Regex Viewing();  // 見るだけのボタン
    [GeneratedRegex($"({Japanese}|{JapaneseFinal})(済み?|先|元)")] private static partial Regex Noun();  // 「削除済み」「送信先」のように、動作を表さないもの
    [GeneratedRegex("^(ok|はい|yes|確認(する)?|続ける|続行(する)?|実行(する)?|適用(する)?|すべてはい|yes to all|continue|proceed|apply)$", RegexOptions.IgnoreCase)] private static partial Regex Yes();
    [GeneratedRegex("^(いいえ|no|すべていいえ|no to all)$", RegexOptions.IgnoreCase)] private static partial Regex No();
    [GeneratedRegex("保存|\\bsaved?\\b", RegexOptions.IgnoreCase)] private static partial Regex Keep();
    [GeneratedRegex("[(][&_]?[a-z0-9][)]|&|(?<![a-z0-9])_|[.]{3}|\\s+$|^\\s+", RegexOptions.IgnoreCase)] private static partial Regex Marks();  // 「削除(D)」「_Delete...」などの飾り
    [GeneratedRegex("(?<=[a-z])(?=[A-Z])|[_.-]")] private static partial Regex Joints();  // btnDelete のような識別子の切れ目

    /// <summary>飾りを除き、「削　除」のように空けた字を詰めたものも加える。</summary>
    static string[] Plain(string text)
    {
        var plain = Marks().Replace(Noun().Replace(text.Normalize(NormalizationForm.FormKC), ""), "");
        return [plain, string.Concat(plain.Where(each => !char.IsWhiteSpace(each)))];
    }

    /// <summary>部品の名前が、取り消せない動作を表すか。</summary>
    static bool Dire(string name) => Plain(name).Any(each => Loss().IsMatch(each) || Deed().IsMatch(each) && !Mere(each));

    /// <summary>「送信一覧」「Order history」のように、見るだけの名前か。「一覧を送信」「確定（一覧へ戻る）」のように、名前の一部でない動作の語があれば違う。</summary>
    static bool Mere(string name) => Viewing().IsMatch(name) && !Verb().IsMatch(name) && !Word().IsMatch(Title().Replace(name, ""));

    /// <summary>周りの文に、取り消せない動作の語があるか。ほかの語が混ざっていても打ち消さない。</summary>
    static bool Risky(string text) => Plain(text).Any(each => Loss().IsMatch(each) || Deed().IsMatch(each) || Keep().IsMatch(each));

    /// <summary>本人に確かめる操作なら、その内容。確かめなくてよければ null。cue は、部品の名前からは分からない動作（キーの意味や、ドラッグで離す所）で、あれば必ず確かめる。</summary>
    Important? Weigh(string operation, HWND window, Part part, Given given, string? cue = null)
    {
        // 値を入れる、開く、スクロールする、一覧の行を選ぶ、だけでは決まらない。行の名前は、動作ではなく中身を表す。
        if (operation is "fill" or "expand" or "scroll" || operation == "select" && part.Row)
            return null;
        var pressing = operation == "press" || Touches.Contains(operation) && Part.Lone.Contains(part.Role);
        var inside = Touches.Contains(operation) && !pressing ? [part] : Walk(part.Element, Brief, out _);  // 入れ物の中の、ほかの部品の文は見ない。
        // 表のセルでは、見えている文が名前ではなく値に入ることがある。
        var names = inside.SelectMany(each => each.Role is "edit" or "document" or "combo_box" or "spinner" ? [each.Name] : new[] { each.Name, each.Value ?? "" }).Append(Property<string>(part.Element, UIA_HelpTextPropertyId) ?? "").Prepend(cue ?? "").Where(each => each != "").Distinct().ToList();
        var known = names.Concat(inside.Select(each => Joints().Replace(each.Element.CachedAutomationId.ToString(), " "))).ToList();
        var named = cue is not null || known.Any(Dire);
        var (agreed, refused) = (known.SelectMany(Plain).Any(Yes().IsMatch), known.SelectMany(Plain).Any(No().IsMatch));
        if (!named && (!pressing || !agreed && !refused && names.Count > 0))
            return null;

        var root = automation.ElementFromHandleBuildCache(window, request);
        var top = part.Element;
        while (Role(top) != "window" && Parent(top) is { } parent && Part.KeyOf(top) != Part.KeyOf(root))
            top = parent;
        // 開いたメニューのように、窓までたどれない部品。そのメニューを調べ、今の窓は開いた元の窓として扱う。
        HWND[] openers = Role(top) != "window" && Part.KeyOf(top) != Part.KeyOf(root) ? [window, .. from] : from;
        // 持ち主のある窓か、窓の中の別の窓なら、ダイアログ。文も欄も、全体が操作に関わる。
        var dialog = !PInvoke.GetWindow(window, GET_WINDOW_CMD.GW_OWNER).IsNull || Surface.Class(window) == "#32770" || Part.KeyOf(top) != Part.KeyOf(root);
        var due = Environment.TickCount64 + Whole;
        var all = Walk(top, Around, out var cut);
        var at = all.FindIndex(each => each.Key == part.Key);
        var words = string.Join('\n', all.Where(each => each.Key != part.Key).Select(each => $"{each.Name}\n{(each.Role is "text" or "edit" or "document" ? Said(each) : "")}"));
        if (!named && !(agreed && (cut || Risky(words)) || refused && (cut || Keep().IsMatch(words)) || names.Count == 0 && dialog && (cut || Risky(words))))
            return null;

        // 何を消し、何を送るかは、選んだ項目と欄の値で決まる。窓の全体を照合し、部品に近い順に見せる。
        var near = dialog || at < 0 ? all : Nearest(all, at);
        var chosen = Chosen(all, due);
        // 窓に出したメニューの項目では、選んだ物が対象になる。読めなければ、そう伝える。
        if (part.Role == "menu_item" && openers == from && !Sights.Loose(window) && !cut && (chosen.Count == 0 || Unread(Surface.Frame(window).Size, Covered(all, Surface.Frame(window))).Count > 0))
            chosen.Add(Texts.Unseen);
        var (sources, more, sourced, brief) = Sources(openers, due);
        cut |= brief;
        var fields = chosen.Select(each => new Field(Texts.Chosen, each)).Concat(sources).Concat(near.Concat(all).DistinctBy(each => each.Key).Where(each => each.Key != part.Key)
            .Select(each => new Field(each.State.GetValueOrDefault("name") as string ?? each.State.GetValueOrDefault("id") as string ?? "", Said(each)))).Concat(more).Where(each => each.Value != "").ToList();
        var text = dialog ? string.Join('\n', all.Where(each => each.Key != part.Key && each.Role is not ("title_bar" or "menu_bar" or "menu_item")).Select(each => each.Name).Where(each => each != "").Distinct())
            : part.Holder is { Row: true } row ? Tidy(row.Words) : "";
        var name = names.Count > 1 ? $"{names[0]}（{string.Join('、', names.Skip(1))}）" : names.FirstOrDefault() ?? (part.Element.CachedAutomationId.ToString() is { Length: > 0 } id ? id : part.Role);
        var detail = operation == "check" ? given.Flag("checked", missing: true) ? "on" : "off" : operation == "select" ? given.Text("how") ?? "only" : "";
        var title = all[0].Name is { Length: > 0 } own ? own : doubtful ? "" : sources.FirstOrDefault()?.Value ?? "";  // メニューには題名がない。
        // 実入力では、同じ部品でも、押し方や離す所が違えば別の操作。
        var way = Touches.Contains(operation) ? new { x = given.Number("x", 0), y = given.Number("y", 0), to = given.Raw("to"), count = given.Number("count", 1), hold = given.List("hold"), key = given.Text("key"), text = given.Text("text") } : null;
        // 同じ行の別のセルや、同じ文の別の行に替わったことにも気づくように、番号も照合する。
        var marks = all.Where(each => each.Selected || each.State.GetValueOrDefault("checked") is true or "mixed").Select(each => each.Key).Concat(sourced);
        var print = Convert.ToHexString(SHA256.HashData(JsonSerializer.SerializeToUtf8Bytes(new { operation, detail, part.Key, part.Print, names, title, fields, marks, text, cut, way })));
        return new(operation, detail, Cut(name)!, known.SelectMany(Plain).Any(Loss().IsMatch) || refused || agreed && Plain(words).Any(Loss().IsMatch), Cut(title)!,
                   [.. fields.Take(Listed).Select(each => new Field(Cut(each.Name)!, each.Value.Length > 500 ? each.Value[..500] + "…" : each.Value))], Math.Max(0, fields.Count - Listed), text.Length > 500 ? text[..500] + "…" : text, cut, print);
    }

    /// <summary>
    /// 開いた元の窓の内容。メニューやダイアログだけを見ても、何を消し、何を送るのかが分からない。
    /// Sources は題名と選択中の項目で、先に見せる。More は欄の値、Marks は照合に使う部品の番号。読めない所があれば、そのことを入れる。
    /// </summary>
    (List<Field> Sources, List<Field> More, List<string> Marks, bool Cut) Sources(HWND[] openers, long due)
    {
        var (sources, more, marks, cut, usual) = (new List<Field>(), new List<Field>(), new List<string>(), false, scope);
        if (doubtful)
            sources.Add(new(Texts.Opener, Texts.Unopened));
        foreach (var opener in openers)
        {
            scope = [opener];
            try
            {
                if (due - Environment.TickCount64 is var left && left <= 0)
                    throw new TimeoutException();
                Surface.Alive(opener);
                var frame = Surface.Frame(opener);
                var all = Walk(automation.ElementFromHandleBuildCache(opener, request), (int)left, out var part);
                sources.Add(new(Texts.Opener, all[0].Name));
                var chosen = Chosen(all, due);
                sources.AddRange(chosen.Select(each => new Field(Texts.Chosen, each)));
                if (chosen.Count == 0 || Unread(frame.Size, Covered(all, frame)).Count > 0)
                    sources.Add(new(Texts.Chosen, Texts.Unseen));
                marks.AddRange(all.Where(each => each.Role != "menu_item" && (each.Selected || each.State.GetValueOrDefault("checked") is true or "mixed")).Select(each => each.Key));
                if (cut |= part)
                    continue;  // 読めた所までの欄は、読むたびに変わる。出すと、許可しても照合が合わない。
                more.AddRange(all.Where(each => each.Role != "menu_item").Select(each => new Field(each.State.GetValueOrDefault("name") as string ?? each.State.GetValueOrDefault("id") as string ?? "", Said(each))));
            }
            catch (Exception error) when (error is COMException or TimeoutException or Refused)  // ダイアログが閉じるまで、部品を読めないアプリがある。
            {
                sources.Add(new(Texts.Opener, Texts.Unopened));
            }
            finally
            {
                scope = usual;
            }
        }
        return (sources, more, marks, cut);
    }
    /// <summary>入力欄の値か、入っているチェック。一覧の行の中のチェックには、行の文を添える。なければ ""。</summary>
    static string Said(Part part) => part.State.GetValueOrDefault("checked") is true or "mixed" ? $"✓ {(part.Holder is { Row: true } ? Line(part) : "")}".TrimEnd() : part.Role switch
    {
        "edit" or "document" or "combo_box" or "spinner" => part.Secret ? "***" : part.Value ?? (part.Role is "edit" or "document" ? Full(part.Element, 5000) : ""),
        "radio_button" when part.State.GetValueOrDefault("selected") is true => "✓",
        _ => "",
    };

    static string Tidy(string words) => string.Join('\n', words.Split('\n', StringSplitOptions.RemoveEmptyEntries).Distinct());

    /// <summary>属する行の文。行の中でなければ、部品の名前。</summary>
    static string Line(Part part) => part.Holder is { Row: true } row ? Tidy(row.Words) : part.Name;

    /// <summary>窓の中で選ばれている項目の文。見えていない行は部品として出ないことがあるので、一覧にも尋ねる。読めない項目と、多すぎて読まない項目は、そのことを入れる。</summary>
    List<string> Chosen(List<Part> found, long due)
    {
        var chosen = new Dictionary<string, string>();
        foreach (var each in found.Where(each => each.Role is not ("radio_button" or "menu_item") && each.Selected))
            chosen[each.Holder is { Row: true } row ? row.Key : each.Key] = Line(each);
        var (unread, left) = (0, 0);
        foreach (var list in found.Where(each => each.Role is "list" or "tree" or "data_grid" or "table"))
            try
            {
                if (list.Element.GetCurrentPattern(UIA_PATTERN_ID.UIA_SelectionPatternId) is not IUIAutomationSelectionPattern pattern || pattern.GetCurrentSelection() is not { } items)
                    continue;
                for (var index = 0; index < items.Length; index++)
                {
                    if (index >= Picked || Environment.TickCount64 > due)
                    {
                        left += items.Length - index;
                        break;
                    }
                    try
                    {
                        var item = items.GetElement(index).BuildUpdatedCache(request);
                        if (!Belongs(item))
                        {
                            unread++;
                            continue;
                        }
                        if (!chosen.ContainsKey(Part.KeyOf(item)))
                            chosen[Part.KeyOf(item)] = Tidy(Walk(item, Brief, out _, row: true)[0].Words);
                    }
                    catch (Exception error) when (error is COMException or TimeoutException)
                    {
                        unread++;
                    }
                }
            }
            catch (Exception error) when (error is COMException or TimeoutException)
            {
                unread++;
            }
        return [.. chosen.Values, .. unread > 0 ? new[] { Texts.Unread(unread) } : [], .. left > 0 ? new[] { Texts.Left(left) } : []];
    }

    /// <summary>found の at 番目の部品と、その中。</summary>
    static List<Part> Inner(List<Part> found, int at) => at < 0 ? [] : [found[at], .. found.Skip(at + 1).TakeWhile(each => each.Depth > found[at].Depth)];

    /// <summary>at 番目の部品を含み、値のある欄が入る、一番狭い範囲。</summary>
    static List<Part> Nearest(List<Part> found, int at)
    {
        for (var (outer, depth) = (at, found[at].Depth); outer >= 0; outer--)
        {
            if (outer != at && found[outer].Depth >= depth)
                continue;
            depth = found[outer].Depth;
            if (Inner(found, outer) is var scope && scope.Any(each => each.Key != found[at].Key && Said(each) != ""))
                return scope;
        }
        return [];
    }
}
