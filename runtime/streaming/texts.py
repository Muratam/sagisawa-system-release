"""配信の API が返す文。"""

# 映っていない理由。ソースと配信で共通
REASONS = {
    "permission": "読み取りの許可待ちです。サイトは操作先のタブで拡張機能「鷺沢システム」を開き、「読取」を選んでもらってください。PC を離れている場合やアプリの確認は Web UI の「PC操作」→「確認待ち」で回答を頼んでください",
    "icon": "Chrome で配信を始めるには、操作先で対象のタブを表示し、拡張機能「鷺沢システム」のアイコンを押してもらってください。押すだけで配信が始まります",
    "declined": "ユーザーが配信を断ったか、サイトやアプリの許可が「拒否」です",
    "stopped_by_user": "ユーザーが Web UI の「PC操作」で配信を止めました。再開や破棄の前にユーザーに確認してください。別の名前で作り直す場合も同じです",
    "peer": "ホストとつながっていません",
    "disconnected": "Chrome か操作プログラムが接続していません",
    "off": "ユーザーが停止しています",
    "media": "映像が途切れたため、接続し直しています",
    "minimized": "ウインドウが最小化されているか、アプリがウインドウを隠しています",
    "missing": "指定の番号のタブかウインドウがありません。操作プログラムの再起動前の番号ではウインドウの取得を新たに始められません。GET /chrome/tabs か GET /computer-use/apps?scope=all で番号を調べ直し、PUT /streaming で設定全体を送ってください",
    "gone": "以前と同じタブやウインドウだと確認できません。GET /chrome/tabs か GET /computer-use/apps?scope=all で番号を調べ直し、PUT /streaming で設定全体を送ってください",
    "child_session": "Child Session で同じウインドウが見つかると自動で再開します。閉じた場合は、映したいウインドウを開き、GET /computer-use/apps?scope=all で番号を調べ直して PUT /streaming で設定全体を送ってください",
    "asker": "配信を頼んだ会話を確認できないか、computer_use の割り当てが外れました。配信できる会話で GET /chrome/tabs か GET /computer-use/apps?scope=all から現在の番号を調べ直し、PUT /streaming で設定全体を送ってください",
    "unasked": "配信を頼んだ会話が動いていないため、アプリの許可を求められません。会話から PUT /streaming で設定全体を送ってください",
    "restricted": "配信できないページ、撮影が制限されたページやウインドウ、または ComputerUse の対象外のアプリです。Chrome はタブを指定してください",
    "busy": "ほかの拡張機能が同じタブを取得しています",
    "outdated": "配信には、接続先の鷺沢システムか Chrome 拡張機能の更新が必要です",
    "unaccepted": "ホストが computer_use を受け付けていません",
    "unsupported": "Windows のホストではありません",
    "encoder": "映像を圧縮できません",
    "failed": "配信を開始または継続できませんでした",
}
BLACKOUT = "このページは配信できないため、接続を保ったままこのタブだけを黒画面・無音にしています。読み取りが許可されるか、許可のあるサイトに移ると自動で戻ります。通知を待たず、設定の再送や配信の作り直しはしないでください"
MISSING = "この名前の配信はありません"
AWAY = "合成ホストに接続できません"
LARGE = "offer が大きすぎます。16 KiB までにしてください"
CROWDED = "視聴者か配信が多すぎるため、これ以上は増やせません。使っていない視聴画面を閉じるか、不要な配信を終えてください"
TOO_LARGE = "鷺沢システム: 配信の電文が大きすぎるため、{peer} に送っていません"
UNRESTORED = "鷺沢システム: 配信「{name}」の記録を読めないため、再開していません: {error}"
HALTED = "ユーザーが Web UI の「PC操作」で止めた配信のため、設定は変更していません。再開してよいかユーザーに確認してください。了承を得たら、POST /streaming/destroy で配信を破棄し、PUT /streaming で作り直してください"
UNSAVED = "ファイルを会話の作業場所に保存できませんでした"
CLOSING = "ランタイムが終わるところです。つながり直したら、同じ after で呼び直してください"
LATE = "合成ホストから時間内に応答がありませんでした"
UNWATCHED = "配信を視聴できるのはユーザーと、許可の条件を満たすチャットとパートナーです。今の 1 コマや履歴を取得できるのは、同じ条件を満たすチャットとパートナーだけです"
UNSHARED = "会話への共有を確認できないソースがあります（{names}）。非表示のものも含め、すべてのソースで許可が必要です。GET /streaming で shareable と状態を確認してください"
UNREADABLE = "この会話には共有できないソースがあります（{names}）。GET /streaming で shareable を確認してください。ウインドウを含む場合は computer_use の割り当ても必要です"
UNMADE = "会話から配信を作成・変更・終了できるのはチャットとパートナーだけです"
UNASSIGNED = "computer_use のウインドウを配信するには、この会話に computer_use の割り当てが必要です"
UNKNOWN = "{host} というホストの登録がありません"
# 履歴（history.py）
UNRECORDED = "履歴がまだありません。GET /streaming の history を確認してください。recording になってから数秒は履歴が空のことがあります"
UNKEPT = "この配信は履歴を残さない設定です。残すには PUT /streaming で history_seconds を 1〜300 にして設定全体を送ってください"
OLD_COMPOSITOR = "履歴を使うには合成ホストの鷺沢システムを更新してください"
RESTARTED = "取り出し中に履歴が消えました。共有の許可、配信の設定、接続状態を確認してください"
BEYOND = "指定した時刻か区間が履歴の範囲外です。available の start_at から end_at までに収めてください"
UNMARKED = "指定した label がありません。GET /streaming/history?name=配信名 の marks を確認してください"
UNHELD = "指定した区間を確保できなかったか、すでに消えています。GET /streaming/history?name=配信名 の holds を確認してください"
BUSY = "取り出しが混み合っています。少し待ってからやり直してください"
UNMADE_FILE = "合成ホストでファイルを作成できませんでした。取り出す区間を短くしてみてください"
