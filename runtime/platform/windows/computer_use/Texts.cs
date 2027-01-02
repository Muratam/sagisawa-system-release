namespace ComputerUse;

/// <summary>画面に出す文。</summary>
static class Texts
{
    public const string Brand = "鷺沢 ";  // どの窓の題名も、これで始める。
    public const string Title = $"{Brand}アプリ操作";
    public const string Connect = "接続";
    public const string Stop = "停止";
    public static string Waiting(int count) => $"確認待ち {count} 件";
    /// <summary>管理の画面に出す。</summary>
    public static string Unmanaged(string why) => $"操作プログラムで予期しない失敗が起きました。済んだかは、今の状態で確かめてください。（詳細: {why}）";

    public static readonly Dictionary<Choice, string> States = new()
    {
        [Choice.Off] = "停止中",
        [Choice.Connected] = "接続中",
    };

    // Child Session
    public const string ChildSessionTitle = $"{Brand}Child Session";
    public static readonly Dictionary<ChildSession.Stage, string> ChildSessionTroubles = new()
    {
        [ChildSession.Stage.Failed] = "Child Session で操作プログラムが 3 分間起動できませんでした。「停止」→「接続」の順に選んでください。直らなければ、中の作業を保存し、Child Session を終えて開き直してください。",
        [ChildSession.Stage.Outdated] = "Child Session が前の版のままです。中の作業を保存してから、タスクトレイの Child Session のアイコン（重なった画面）を右クリックして「終える…」を選び、開き直してください。",
        [ChildSession.Stage.Stuck] = "ボタンかキーを 5 分間離せず、入力を止めています。Child Session を表示し、管理者の確認に答えるか、管理者権限のウインドウを閉じてください。どちらもなければ、中の作業を保存し、Child Session を終えて開き直してください。",
    };
    public static string ChildSessionUnopened(string why) => $"Child Session を表示するウインドウを起動できませんでした。もう一度開いてください。（Windows の説明: {why}）";
    public const string ChildSessionVanished = "Child Session を表示するウインドウが開かなかったか、すぐに閉じました";
    public const string ChildSessionSilent = "Child Session で操作プログラムを起動してから 30 秒たっても接続できません";
    public const string ChildSessionShort = "Child Session で操作プログラムが繰り返し終了しました";
    public const string ChildSessionSee = "表示する";
    public const string ChildSessionHide = "隠す";
    public const string ChildSessionEnd = "終える…";
    public const string ChildSessionReady = "Child Session の準備ができました。今は隠れています。表示や終了は Web UI の「PC操作」か、タスクトレイの Child Session のアイコン（重なった画面）の右クリックメニューから選べます。";
    public const string ChildSessionEnding = "Child Session を終えますか？\n中のアプリはすべて閉じ、保存していない内容は失われます。";
    public const string ChildSessionLeft = "中のアプリは動いたままです。もう一度開いてサインインすると、続きから使えます。";
    public const string ChildSessionCut = $"Child Session の表示が切れました。{ChildSessionLeft}";
    public const string ChildSessionAsking = "操作先の PC で、Child Session を終了するかどうか確認してください。";
    public const string ChildSessionRejected = "サインインが 2 回断られたため、中止しました。もう一度開き、Windows アカウントのパスワードを入力してください。PIN は使えません。";
    public const string ChildSessionLate = "5 分以内にサインインできませんでした。もう一度開いてください。";

    // 配信
    /// <summary>ランタイムのログに出す。why は、直し方の分かる理由。</summary>
    public static string Unstreamable(string why) => $"配信の部品を使えません（{why}）。アプリは引き続き操作できます。部品を直したら、この PC で合成している配信をすべて破棄してから作り直してください。設定を送り直すだけでは復旧しません。";

    /// <summary>ランタイムのログに出す。</summary>
    public static string Unmade(string why) => $"配信の履歴からファイルを作成できませんでした（{why}）";

    /// <summary>ランタイムのログに出す。from は管理するホストで、手元なら空。</summary>
    public static string Unreadable(string from, string why) => $"{(from == "" ? "手元" : from)} から届いた配信設定を読み取れません（{why}）。前の設定で続けます。有効な設定が 120 秒間届かなければ、このホストから依頼された配信を終了します。";

    // 一覧と未割当の窓の取得の確認
    /// <summary>許可の名前（Lookups.cs）ごとの、頼まれたこと。</summary>
    public static readonly Dictionary<string, string> Lookups = new() { ["app_list"] = "全アプリ一覧を読む", ["installed_apps"] = "インストール済みアプリ一覧を読む", ["attach"] = "未割当のウインドウを担当する" };
    public const string WindowTitle = "題名";
    public const string WindowTarget = "対象の ID";
    // インストール済みのアプリの一覧を、ユーザーに確かめるときに見せる条件
    public const string Query = "キーワード";
    public const string Limit = "最大件数";
    public const string From = "開始位置（何件目から）";

    // アプリの見分け方
    public const string UnknownApp = "識別できないアプリ";
    public static string Publisher(string name, string path) => $"発行元: {name}\n{path}";
    public static string Unsigned(string path) => $"ファイル内に署名なし（更新後は別のアプリとして扱います）\n{path}";
    public static string Store(string id) => $"ストアアプリ: {id}";
}
