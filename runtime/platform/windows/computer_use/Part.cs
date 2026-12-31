using System.Text;
using Windows.Win32.UI.Accessibility;
using static Windows.Win32.UI.Accessibility.UIA_PROPERTY_ID;

namespace ComputerUse;

sealed partial class Elements
{
    /// <summary>調べた時点の部品。</summary>
    sealed class Part
    {
        static readonly HashSet<string> Lists = ["list", "tree", "data_grid", "table"];
        static readonly HashSet<string> Rows = ["list_item", "data_item", "tree_item"];
        /// <summary>名前が自身ではなく、中の文字に付くことがある部品。</summary>
        public static readonly HashSet<string> Lone = ["button", "split_button", "menu_item", "hyperlink", "check_box", "radio_button"];

        readonly StringBuilder inside = new();  // 中の部品の名前と値。Holder になる部品だけが使う。

        public IUIAutomationElement Element { get; }
        public int Depth { get; }
        public string Key { get; }
        public string Role { get; }
        public string Name { get; }
        /// <summary>値の全文。秘密の欄なら null。</summary>
        public string? Value { get; }
        public bool Secret { get; }
        /// <summary>選ばれているか。UI Automation の選択に対応せず、古い仕組み（MSAA）の状態にだけ出す表もある。</summary>
        public bool Selected => State.GetValueOrDefault("selected") is true || (Property<int>(Element, UIA_LegacyIAccessibleStatePropertyId) & 0x2) != 0;  // STATE_SYSTEM_SELECTED
        /// <summary>空の項目を除いた、会話に見せる状態。位置とフォーカスは含めない。</summary>
        public Dictionary<string, object?> State { get; }
        /// <summary>頼める操作（Acts.cs）。scroll は、中を送れる部品だけに付ける。</summary>
        public List<string> Actions { get; }
        /// <summary>この部品が属する行かボタンなど。自身のこともある。</summary>
        public Part? Holder { get; }
        /// <summary>一覧の行か。中の部品は、同じ位置の別の行に使い回されることがあるので、行の文と合わせて見分ける。</summary>
        public bool Row { get; }

        /// <summary>一覧の行の始まりか。outer は一つ外の部品の種類、within はすでに行の中か。表では、行ではなくセルの種類が data_item のことがある。group は、行をまとめたもの。</summary>
        public static bool Starts(string role, string? outer, bool within) =>
            outer is not null && Lists.Contains(outer) && role is not ("scroll_bar" or "header" or "button" or "group") || Rows.Contains(role) && !(within && role == "data_item");

        /// <summary>outer は一つ外の部品。分からないときは、行かどうかを row で渡す。</summary>
        public Part(IUIAutomationElement element, int depth, Part? outer = null, bool row = false)
        {
            var holder = outer?.Holder;
            (Element, Depth, Key, Role, Name) = (element, depth, KeyOf(element), Elements.Role(element), element.CachedName.ToString());
            Secret = Property<bool?>(element, UIA_IsPasswordPropertyId) == true;
            Value = Secret ? null : Property<string>(element, UIA_ValueValuePropertyId);
            Row = row || Starts(Role, outer?.Role, holder is { Row: true });
            Holder = Row || Lone.Contains(Role) && holder is not { Row: true } ? this : holder;
            if (Holder != this)
                Holder?.inside.Append(Name).Append('\n').Append(Value).Append('\n');
            var expanded = Property<int?>(element, UIA_ExpandCollapseExpandCollapseStatePropertyId) switch { 0 => false, 1 or 2 => true, _ => (bool?)null };
            var (across, down) = (Property<bool?>(element, UIA_ScrollHorizontallyScrollablePropertyId) == true, Property<bool?>(element, UIA_ScrollVerticallyScrollablePropertyId) == true);
            State = new Dictionary<string, object?>
            {
                ["role"] = Role, ["name"] = Cut(Name), ["id"] = Cut(element.CachedAutomationId.ToString()),
                ["value"] = Cut(Value) ?? (Secret ? null : Property<double?>(element, UIA_RangeValueValuePropertyId) as object),
                ["minimum"] = Property<double?>(element, UIA_RangeValueMinimumPropertyId), ["maximum"] = Property<double?>(element, UIA_RangeValueMaximumPropertyId),
                ["checked"] = Property<int?>(element, UIA_ToggleToggleStatePropertyId) switch { 0 => false, 1 => true, 2 => "mixed", _ => null },
                ["selected"] = Property<bool?>(element, UIA_SelectionItemIsSelectedPropertyId), ["expanded"] = expanded,
                ["scroll_x"] = across ? Math.Round(Property<double>(element, UIA_ScrollHorizontalScrollPercentPropertyId), 1) : null,
                ["scroll_y"] = down ? Math.Round(Property<double>(element, UIA_ScrollVerticalScrollPercentPropertyId), 1) : null,
                ["readonly"] = True(Property<bool?>(element, UIA_ValueIsReadOnlyPropertyId)), ["disabled"] = True(!element.CachedIsEnabled), ["secret"] = True(Secret),
            }.Where(each => each.Value is not (null or "")).ToDictionary();
            Actions = [];
            void Can(string action, bool able)
            {
                if (able)
                    Actions.Add(action);
            }
            Can("press", Property<bool>(element, UIA_IsInvokePatternAvailablePropertyId) && !Fronting(element));
            Can("fill", !Secret && Role != "title_bar" && (Property<bool?>(element, UIA_ValueIsReadOnlyPropertyId) == false || Property<bool?>(element, UIA_RangeValueIsReadOnlyPropertyId) == false));
            Can("select", State.ContainsKey("selected"));
            Can("check", State.ContainsKey("checked"));
            Can("expand", expanded is not null && !Fronting(element));
            Can("scroll", across || down);
        }

        /// <summary>窓の中での番号。部品がなくなった後は、別の部品に使い回されることがある。</summary>
        public static string KeyOf(IUIAutomationElement element) => string.Join('.', Property<int[]>(element, UIA_RuntimeIdPropertyId) ?? []);

        /// <summary>行かボタンなどの、自身と中の文。</summary>
        public string Words => $"{Name}\n{Value}\n{inside}";

        /// <summary>会話に見せたものと同じかを確かめる文。ref が指す部品が、別の物に使い回されたことに気づくため。状態は含めない。</summary>
        public string Print => string.Join('\n', Role, Element.CachedAutomationId, Name, Holder?.Name, Holder?.Row == true ? Holder.Value : null, Holder?.inside);

        public bool Same(Part other) => Value == other.Value && State.Count == other.State.Count && State.All(each => other.State.TryGetValue(each.Key, out var value) && Equals(each.Value, value));

        public bool Fits(string? role, string? name, string? id) =>
            (role is null || Role == role) && (name is null || Name.Contains(name, StringComparison.CurrentCultureIgnoreCase)) && (id is null || Element.CachedAutomationId.ToString() == id);

        /// <summary>窓の左上から数えた位置。</summary>
        public Rectangle Place(Rectangle frame)
        {
            var area = Element.CachedBoundingRectangle;
            return Rectangle.FromLTRB(area.left - frame.Left, area.top - frame.Top, area.right - frame.Left, area.bottom - frame.Top);
        }

        static bool? True(bool? value) => value == true ? true : null;
    }
}
