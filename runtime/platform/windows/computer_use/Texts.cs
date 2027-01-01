namespace ComputerUse;

/// <summary>画面に出す文。</summary>
static class Texts
{
    public const string Title = "鷺沢 アプリ操作";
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

    // 裏の画面
    public const string BackTitle = "鷺沢 裏の画面";
    public static readonly Dictionary<Back.Stage, string> BackTroubles = new()
    {
        [Back.Stage.Failed] = "裏の画面で操作プログラムが 3 分間起動できませんでした。「停止」→「接続」の順に選んでください。直らなければ、中の作業を保存し、裏の画面を終えて開き直してください。",
        [Back.Stage.Outdated] = "裏の画面が前の版のままです。中の作業を保存してから、青い「裏」を右クリックして「終える…」を選び、裏の画面を開き直してください。",
        [Back.Stage.Stuck] = "ボタンかキーを 5 分間離せず、入力を止めています。裏の画面を表示し、管理者の確認に答えるか、管理者権限のウインドウを閉じてください。どちらもなければ、中の作業を保存し、裏の画面を終えて開き直してください。",
    };
    public static string BackUnopened(string why) => $"裏の画面を表示するウインドウを起動できませんでした。もう一度開いてください。（Windows の説明: {why}）";
    public const string BackVanished = "裏の画面を表示するウインドウが開かなかったか、すぐに閉じました";
    public const string BackSilent = "裏の画面で操作プログラムを起動してから 30 秒たっても接続できません";
    public const string BackShort = "裏の画面で操作プログラムが繰り返し終了しました";
    public const string BackMark = "裏";
    public const string BackSee = "表示する";
    public const string BackHide = "隠す";
    public const string BackEnd = "終える…";
    public const string BackReady = "裏の画面の準備ができました。今は隠れています。表示や終了は Web UI の「PC操作」か、青い「裏」の右クリックメニューから選べます。";
    public const string BackEnding = "裏の画面を終えますか？\n中のアプリはすべて閉じ、保存していない内容は失われます。";
    public const string BackLeft = "中のアプリは動いたままです。もう一度開いてサインインすると、続きから使えます。";
    public const string BackCut = $"裏の画面の表示が切れました。{BackLeft}";
    public const string BackAsking = "操作先の PC で、裏の画面を終了するかどうか確認してください。";
    public const string BackRejected = "サインインが 2 回断られたため、中止しました。もう一度開き、Windows アカウントのパスワードを入力してください。PIN は使えません。";
    public const string BackLate = "5 分以内にサインインできませんでした。もう一度開いてください。";
    public const string Saves = "（保存）";

    // 配信
    /// <summary>ランタイムのログに出す。why は、直し方の分かる理由。</summary>
    public static string Unstreamable(string why) => $"配信の部品を使えません（{why}）。アプリは引き続き操作できます。部品を直したら、この PC で合成している配信をすべて破棄してから作り直してください。設定を送り直すだけでは復旧しません。";

    /// <summary>ランタイムのログに出す。from は管理するホストで、手元なら空。</summary>
    public static string Unreadable(string from, string why) => $"{(from == "" ? "手元" : from)} から届いた配信設定を読み取れません（{why}）。前の設定で続けます。有効な設定が 120 秒間届かなければ、このホストから依頼された配信を終了します。";

    // 取り消せない操作の確認
    static readonly Dictionary<string, string> Deeds = new() { ["press"] = "押します", ["checkon"] = "オンにします", ["checkoff"] = "オフにします", ["selectonly"] = "選びます", ["selectadd"] = "選択に加えます", ["selectremove"] = "選択から外します", ["click"] = "クリックします", ["drag"] = "ドラッグします", ["key"] = "キーで操作します", ["type"] = "入力した文字で実行することがあります" };
    public static string Act(Important act) => $"「{act.Name}」を{Deeds[act.Operation + act.Detail]}";
    public const string Chosen = "選択中";
    public const string Opener = "開いた元のウインドウ";
    public const string Unseen = "（選択中の項目を読み取れない所があります。対象を元のウインドウで確かめてください）";
    public const string Unopened = "（読み取れません。対象を元のウインドウで確かめてください）";
    public static string Unread(int count) => $"（読めない項目 {count} 件）";
    public static string Left(int count) => $"（ほか {count} 件）";

    // アプリの見分け方
    public const string UnknownApp = "識別できないアプリ";
    public static string Publisher(string name, string path) => $"発行元: {name}\n{path}";
    public static string Unsigned(string path) => $"ファイル内に署名なし（更新後は別のアプリとして扱います）\n{path}";
    public static string Store(string id) => $"ストアアプリ: {id}";
}
