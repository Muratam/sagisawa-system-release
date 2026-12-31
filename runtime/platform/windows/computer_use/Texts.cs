namespace ComputerUse;

/// <summary>画面に出す文。</summary>
static class Texts
{
    public const string Title = "鷺沢 アプリ操作";
    public const string Connect = "接続";
    public const string Disconnect = "切断";
    public const string Stop = "緊急停止";
    public const string Release = "緊急停止を解除（未接続に戻る）";

    public static readonly Dictionary<Choice, string> States = new()
    {
        [Choice.Off] = "未接続",
        [Choice.Connected] = "接続中",
        [Choice.Stopped] = "緊急停止中",
    };

    // 裏の画面
    public const string BackTitle = "鷺沢 裏の画面";
    public static readonly Dictionary<Back.Stage, string> Backs = new()
    {
        [Back.Stage.Closed] = "裏の画面を開く…",
        [Back.Stage.Signing] = "裏の画面: サインイン待ち",
        [Back.Stage.Starting] = "裏の画面: 準備中",
        [Back.Stage.Open] = "裏の画面: 使用中",
        [Back.Stage.Waiting] = "裏の画面: 接続すると準備を続けます",
        [Back.Stage.Failed] = "裏の画面: 準備できませんでした",
        [Back.Stage.Outdated] = "裏の画面: 前の版のため、開き直しが必要",
        [Back.Stage.Stuck] = "裏の画面: ボタンかキーを離せません",
    };
    public const string BackDisabled = "裏の画面を使うには、Windows の「子セッション」を一度だけ有効にする必要があります。\n\n1. スタートを右クリックし、「ターミナル（管理者）」を開きます。\n2. 次の 1 行を貼り付けて Enter を押します。True と出れば完了です。\n\n(Add-Type -Name Child -PassThru -MemberDefinition '[DllImport(\"wtsapi32.dll\")] public static extern bool WTSEnableChildSessions(bool on);')::WTSEnableChildSessions($true)\n\n3. もう一度「裏の画面を開く…」を選びます。\n\n元に戻すには、最後の $true を $false に変えて実行します。";
    public static readonly Dictionary<Back.Stage, string> BackTroubles = new()
    {
        [Back.Stage.Failed] = "裏の画面で操作プログラムが 3 分間起動できませんでした。「切断」→「接続」の順に選んでください。直らなければ、中の作業を保存し、裏の画面を終えて開き直してください。",
        [Back.Stage.Outdated] = "裏の画面が前の版のままです。中の作業を保存してから、青い「裏」を右クリックして「終える…」を選び、裏の画面を開き直してください。",
        [Back.Stage.Stuck] = "ボタンかキーを 5 分間離せず、入力を止めています。裏の画面を表示し、管理者の確認に答えるか、管理者権限のウインドウを閉じてください。どちらもなければ、中の作業を保存し、裏の画面を終えて開き直してください。",
    };
    public static string BackUnopened(string why) => $"裏の画面を開けませんでした。もう一度「裏の画面を開く…」を選んでください。\n理由: {why}";
    public const string BackVanished = "裏の画面を表示するウインドウが開かなかったか、すぐに閉じました";
    public const string BackSilent = "裏の画面で操作プログラムを起動してから 30 秒たっても接続できません";
    public const string BackShort = "裏の画面で操作プログラムが繰り返し終了しました";
    public const string BackMark = "裏";
    public const string BackToggle = "裏の画面を表示・隠す";
    public const string BackQuit = "裏の画面を終える…";
    public const string BackSee = "表示する";
    public const string BackHide = "隠す";
    public const string BackEnd = "終える…";
    public const string BackReady = "裏の画面の準備ができました。今は隠れています。表示するときや終えるときは、青い「裏」を右クリックしてください。";
    public const string BackEnding = "裏の画面を終えますか？\n中のアプリはすべて閉じ、保存していない内容は失われます。";
    public const string BackCut = "裏の画面の表示が切れました。中のアプリは動いたままです。もう一度開いてサインインすると、続きから使えます。";
    public const string BackRejected = "サインインが 2 回断られたため、中止しました。もう一度開き、Windows アカウントのパスワードを入力してください。PIN は使えません。";
    public const string BackLate = "5 分以内にサインインできませんでした。もう一度「裏の画面を開く…」を選んでください。";
    public const string Saves = "（保存）";

    // 配信
    public static string Live(int count, DateTime? seen) => count == 0 ? "配信していません" : $"この PC で配信中　{count} 件" + (seen is { } at ? $"（AI が最後に見た時刻 {at.ToString(at.Date == DateTime.Today ? "H:mm" : "M/d H:mm")}）" : "");
    public const string StopStreams = "配信を止める";
    /// <summary>ランタイムのログに出す。why は、直し方の分かる理由。</summary>
    public static string Unstreamable(string why) => $"配信の部品を使えません（{why}）。アプリは引き続き操作できます。部品を直したら、この PC で合成している配信をすべて破棄してから作り直してください。設定を送り直すだけでは復旧しません。";

    /// <summary>ランタイムのログに出す。from は管理するホストで、手元なら空。</summary>
    public static string Unreadable(string from, string why) => $"{(from == "" ? "手元" : from)} から届いた配信設定を読み取れません（{why}）。前の設定で続けます。有効な設定が 120 秒間届かなければ、このホストから依頼された配信を終了します。";

    // 許可の画面
    public static string OpenPermits(int waiting) => waiting == 0 ? "アプリの許可…" : $"アプリの許可…（{waiting} 件の確認待ち）";
    public const string PermitTitle = "鷺沢 アプリ操作: アプリの許可";
    public const string Asking = "確認待ち";
    /// <summary>許可が及ぶ会話。peers は、操作を受け付ける別のホスト。</summary>
    static string Scope(string[] peers) => peers.Length == 0 ? "この機能を割り当てた全チャットと全パートナーに共通" : $"この PC と別のホスト（{string.Join("・", peers)}）の\nこの機能を割り当てた全チャットと全パートナーに共通";
    /// <summary>「読み取りを許可」が、配信まで含むこと。</summary>
    const string Streaming = "「読み取りを許可」には、撮影と部品の読み取りに加え、\n映像と音声を続けて配信する許可も含まれます。\nAI（チャットとパートナー）にも\n映像・音声・今の 1 コマが渡ります。\nパスワードなどの秘密は伏せません。\n会話の記録に残ることがあります。";
    public static string Ask(string who, string app, Level needs, string[] peers) => $"{who} からの依頼です。\n対象は「{app}」のすべてのウインドウです。{(needs == Level.Operate ? "" : "\n許可するまで、題名や中身は会話に伝わりません。")}\n{(needs == Level.Operate ? "アプリの操作も許可しますか？" : "撮影・読み取り・配信を許可しますか？")}\n{Streaming}\n「操作も許可」なら、ボタンの操作や文字の入力もできます。\n{Scope(peers)}です。\n次回も有効です。取り消すには「断る」を選びます。";
    public const string Deny = "断る";
    public const string AllowRead = "読み取りを許可";
    public const string AllowOperate = "操作も許可";
    public const string Newcomer = "個別に設定していないアプリ";
    public static string PermitList(string[] peers) => $"{Streaming}\n以前に個別に許可したアプリも、一括で読み取りを許可したアプリも\n再確認なしで配信できます。操作はアプリごとに許可します。\n設定は次回も有効です。\n{Scope(peers)}です。\n一括の許可を取り消すには、上の選択欄を「確認する」に戻します。\n個別の許可は残ります。取り消すには「断る」を選びます。";
    public static string NoPermits(string[] peers) => $"{Streaming}\n一括で読み取りを許可すると、個別設定のないアプリは\n再確認なしで配信できます。操作はアプリごとに許可します。\n個別の設定はまだありません。\n{Scope(peers)}で、次回も有効です。\n一括の許可を取り消すには、上の選択欄を「確認する」に戻します。";
    public const string Forget = "個別設定を削除";
    public static readonly Dictionary<Level, string> Levels = new() { [Level.Deny] = "断る", [Level.Ask] = "確認する", [Level.Read] = "読み取りを許可", [Level.Operate] = "操作も許可" };

    // 取り消せない操作の確認
    static readonly Dictionary<string, string> Deeds = new() { ["press"] = "押します", ["checkon"] = "オンにします", ["checkoff"] = "オフにします", ["selectonly"] = "選びます", ["selectadd"] = "選択に加えます", ["selectremove"] = "選択から外します", ["click"] = "クリックします", ["drag"] = "ドラッグします", ["key"] = "キーで操作します", ["type"] = "入力した文字で実行することがあります" };
    public static string Ask(string who, string app, Important act) => $"{who} からの依頼です。\n「{app}」のウインドウ「{act.Title}」で\n「{act.Name}」を{Deeds[act.Operation + act.Detail]}。許可しますか？";
    public const string Final = "この操作は元に戻せないことがあります。";
    public const string Once = "宛先や金額、削除する内容は元のウインドウでも確認してください。\n許可した時点ではまだ実行されません。\n同じ会話がこの操作を 10 分以内に 1 回だけ実行できます。";
    public const string Granted = "許可しました。操作はまだ実行されていません。\n同じ会話がこの操作を 10 分以内に 1 回だけ実行できます。";
    public const string Chosen = "選択中";
    public const string Opener = "開いた元のウインドウ";
    public const string Unseen = "（選択中の項目を読み取れない所があります。対象を元のウインドウで確かめてください）";
    public const string Unopened = "（読み取れません。対象を元のウインドウで確かめてください）";
    public static string Unread(int count) => $"（読めない項目 {count} 件）";
    public static string Left(int count) => $"（ほか {count} 件）";
    public const string AllowOnce = "1 回だけ許可";
    public static string Detail(Important act) => string.Join('\n', new[] { act.Text }.Concat(act.Fields.Select(each => $"{each.Name}: {each.Value}")).Concat(
        [act.Omitted > 0 ? $"（ほか {act.Omitted} 項目を省略）" : "", act.Cut ? "（部品が多いため、ウインドウの一部しか読み取れませんでした）" : ""]).Where(each => each != "")) is { Length: > 0 } detail ? detail : "（入力欄や周りの文は見つかりません）";

    // アプリの見分け方
    public const string UnknownApp = "識別できないアプリ";
    public static string Publisher(string name, string path) => $"発行元: {name}\n{path}";
    public static string Unsigned(string path) => $"ファイル内に署名なし（更新後は別のアプリとして扱います）\n{path}";
    public static string Store(string id) => $"ストアアプリ: {id}";
}
