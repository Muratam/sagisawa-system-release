# ランタイムの構成とデータの管理

- **本体を変更する**　[主要モジュール](#主要モジュール)・[OS ごとの違い](#os-ごとの違い)・[ツールの権限](#ツールの権限)・[Web 検索](#web-検索と-url-の読み込み)・[CLI への接続](#ai-の-cli-への接続)・[モデルと利用枠](#モデルの候補と利用枠復旧時刻の取得)
- **データを管理する**　[保存場所と保持期間](#利用ファイルパスリスト)・[保存先の権限](#設定とソケット)・[控えと復元](#控えの取り方と復元)・[タスクの片付け](#作業場所とタスクのファイル)・[CLI の記録と認証](#ai-の-cli-の保存先)・[SQLite](#sqlite-に保存する記録)・[ツールの入出力](#ツールの入出力の記録)

## 主要モジュール

[sagisysctl](../sagisysctl/readme.md) が常駐と GitHub 認証を管理する。管理コマンドと端末からの直接起動は、どちらも [runtime.main](../runtime/main.py) を通り、[runtime](../runtime/__init__.py) が起動・停止と操作ループを管理する。[config](../runtime/config.py) が入口の設定を読み、[projects](../runtime/projects.py) が登録と実行上限を読み直す。変更の反映方法は[ランタイムの更新](operations.md#ランタイムの更新)を参照。

| 変更したい処理 | 読み始める場所 |
|---|---|
| 実行環境 | [env.py](../sagisysctl/shared/env.py) が道具と仮想環境を用意し、[tools.py](../runtime/tools.py) が使用する版と場所を調べる |
| [Web 画面と Chrome 拡張の画面](../webui/readme.md) | [画面のソース](../webui/)を [webui.py](../sagisysctl/shared/webui.py) がビルドし、成功したときだけ使用中の成果物を切り替える |
| [ユーザーの名前と画像](#ユーザーの名前と画像の取得) | [user](../runtime/user.py) が取得と保存、[github](../runtime/github.py) が認証の読み取りと通信、[icon](../runtime/icon.py) がパートナーと共通の画像の形を受け持つ |
| [ローカル API](api.md) | [http](../runtime/api/http.py) で接続元を調べ、[routes](../runtime/api/routes.py) で権限を確かめて機能ごとのファイルに振り分ける。入力の形は [validation](../runtime/api/validation.py) が確かめる。経路と OpenAPI は [spec](../runtime/api/spec.py) |
| [ホスト間のコピー](files.md#ホスト間のコピー) | [copies](../runtime/api/copies.py) が操作ループの外で[相手から分けて読み](peers.md#電文ごとの権限と優先順)、`version` とサイズを確かめてから保存先に移す。同時に保存できるのはホストごとに 4 件まで。空きがなければ `503` |
| [ファイルの閲覧](files.md) | [browse](../runtime/browse.py) が公開範囲を判定し、操作ループの外で読む。手元と接続先で別々に各 4 件まで。5 秒待っても空かなければ `503` |
| [PC 操作の管理](system-chat.md#pc操作を開く) | [pc](../runtime/pc/) が Chrome 拡張と Windows の操作プログラムから状態を受け取り、ユーザーの回答や設定変更を操作先に取り次ぐ。許可の判定と保存は操作先が行う |
| [`computer_use`](computer_use.md#導入と設定) | [connection](../runtime/computer_use/connection.py) が[操作プログラム](../runtime/platform/windows/computer_use/)（C#）を起動し、応答を監視する。窓口（`tray`）はタスクトレイの表示、アプリごとの許可（[Permits](../runtime/platform/windows/computer_use/Permits.cs)）、ウインドウの担当（[Seats](../runtime/platform/windows/computer_use/Seats.cs)）を受け持ち、要求のたびに担当と許可を確かめる。撮影・読み取り・操作は会話ごとの作業プロセス（`work`）が行う。アプリに操作を送る直前に作業プロセスが窓口に知らせるので、中断時に未着手と結果不明を区別できる。結果が会話に届いていない操作は、会話のあるホストの [doubts](../runtime/computer_use/doubts.py) が残す。[別のホストの会話](computer_use.md#別のホストから操作する)は [visitors](../runtime/computer_use/visitors.py) が覚え、まだ動いているかを相手のホストに確かめる。時間切れになると、窓口はその会話の作業プロセスだけを終了する。<br>Child Session は Windows の子セッションで、[ChildSession](../runtime/platform/windows/computer_use/ChildSession.cs) がつなぐ。表示用のウインドウ（`child-session`、[View](../runtime/platform/windows/computer_use/View.cs)）は一時的なタスクで起動し、ランタイムが終わっても残るので、サインインが続く。中の操作役（`hand`、[Hand](../runtime/platform/windows/computer_use/Hand.cs)）は窓口ごとに起動し直す。許可と担当は、Child Session のウインドウでも窓口だけが決める。マウスとキーの実入力（[Input](../runtime/platform/windows/computer_use/Input.cs)）は、操作役が起動した `work` だけが行い、1 回送るたびに、窓口が調べた子セッションの中にいることを確かめる。押す前から離し終えるまで、[Shield](../runtime/platform/windows/computer_use/Shield.cs) が、Child Session に入るユーザーの入力を止める。操作と引数は [operations](../runtime/computer_use/operations.py) |
| [映像と音声の配信](streaming.md) | [streaming](../runtime/streaming/) の `manager` が配信名と設定を管理し、取得・合成に必要な設定（`want`）を送り、現状（`have`）を集める。`agent` が拡張機能と操作プログラムに取り次ぐ。[配信の変化を待つ](api.md#配信の変化と-ai-の操作を受け取る)間は `manager` が取得元に操作位置を求め、操作の履歴を保持する。`events` が操作位置を合成後の座標に換算し、ウインドウの表示範囲とともに応答にまとめる。設定の定義と検査は `settings`、状態やエラーの説明は `texts` が担う。ホスト間の制御と 1 コマの受け渡しは [peers/streaming.py](../runtime/peers/streaming.py) が担う。視聴用の映像と音声は WebRTC で直接送る。合成ホストの操作プログラムが配信の履歴をメモリに残し、`history` が区間を指定して取り出す。ホスト間の受け渡しは [peers/media.py](../runtime/peers/media.py) が担う。 |
| [別のホストとの通信](peers.md) | [peers](../runtime/peers/) の `link` が接続、`relay`・`remote`・`drive` が中継、`desk` が統括への受け渡し、`book` が保存と再送を担う。[`sagisysctl link`](peers.md#link-のコマンド) は `manage` |
| [画面の Web サーバー](../runtime/web/readme.md) | [runtime/web](../runtime/web/) がランタイムとは別のプロセスで [Web 画面](system-chat.md)を配信し、許可した操作だけをローカル API に中継する |
| タスク | [operations](../runtime/operations.py) で担当を確かめて作業場所を準備・片付ける。[work](../runtime/work.py) で依存と段階を判定し、[tasks](../runtime/tasks.py) で進捗や報告を更新する |
| 会話と通知 | [manager](../runtime/conversations/manager.py) が会話の起動・停止・再開と報告の配信、[session](../runtime/conversations/session.py) が個々の会話の接続・発言の待ち列・休止を管理する。指示文は [instructions](../runtime/conversations/instructions.py) が[AI に渡す文書](#ai-に渡す文書)から組み立てる。再開・復帰で添える通知文は [recovery](../runtime/conversations/recovery.py)。宛先と返送は [roles](../runtime/roles.py)、統括の交代は [handover](../runtime/handover.py)、ワーカーとレビュワーの復帰と、パートナーを含む[続きの通知](operations.md#続きの通知)は [revival](../runtime/revival.py) |
| AI とコマンド | [adaptors](../runtime/adaptors/) が CLI に接続し、[mcp](../runtime/mcp.py) が[シェル MCP](../mcps/shell/readme.md) に取り次ぐ。コマンドの実行と停止は [jobs](../runtime/jobs.py) |
| 記録 | [history](../runtime/history.py) が発言履歴、[steps](../runtime/steps.py) が返答の経過を扱う。[events](../runtime/events.py) と [store](../runtime/store.py) が更新をまとめて保存する |

発言に付ける情報の型は [metadata](../runtime/metadata.py)、AI に渡す通知文は [notices](../runtime/notices.py) で定める。保存場所・用途・削除時期の変更が運用に影響するときは、[保存場所の一覧](#利用ファイルパスリスト)も一緒に更新する。

## OS ごとの違い

OS で異なる処理は [runtime/platform/](../runtime/platform/) に置く。呼び出し側は `from runtime import platform` で[公開名](../runtime/platform/__init__.py)を使う。OS を判定する分岐や `os.killpg`・`/proc`・`fcntl`・`AF_UNIX`・`start_new_session` の直接利用はここに集める。例外は隔離方法が異なる [Antigravity](#antigravity-の接続) と[端末のチャット](../runtime/cui/readme.md)。

1. [linux](../runtime/platform/linux/)・[macos](../runtime/platform/macos/)・[windows](../runtime/platform/windows/) で呼び出し方をそろえる。Linux と macOS の共通部分は [posix.py](../runtime/platform/posix.py) に置く。
2. リポジトリ直下で `mypy .`、`mypy --platform darwin .`、`mypy --platform win32 .` を実行する。
3. `platform.SOURCES` にあるファイルを変えたら再起動する。[AI 接続とシェル MCP の再読込](operations.md#ai-接続とシェル-mcp-の再読込)では反映できない。Windows の `worktree_commands.py` は実行のたびに読む。

### プロセスを起動して止める

- AI の CLI と照会は `spawn` で起動し、返された `Popen` を保持する。
- 会話のコマンドは `shell(command, cwd, output, stdin, env)` に渡す。Bash または PowerShell 7 で実行し、`stdin` を標準入力に、標準出力と標準エラーを `output` に渡す。`read_pipe` は時間切れなら `None`、終端なら空のバイト列を返す。
- **シェルが先に終了しても子孫を止める。** [jobs](../runtime/jobs.py) では終了を回収しない `exited` で調べ、`kill` の後に `wait` で回収する。先に回収すると PID が再利用され得る。
- 強制終了の判定には `KILLED`、再起動をまたぐ照合には PID で始まる `identity` を使う。対象がなければ空文字になる。
- CLI が記録を書き終えるのを待つときは `stop_group` を使う。Linux と macOS ではグループに SIGTERM を送り、最大 3 秒後に残りを強制終了する。Windows は `leave` に終了を伝える処理を渡したときだけ最大 3 秒待つ。すぐに強制終了すると最後の発言が残らず、再開時に文脈が欠けることがある。
- 起動前の権限検査は `guard`、二重起動の防止と操作の待ち受け・再起動は `Seat`、操作側の接続は `control` に任せる。終了シグナルは `STOPS` を使う。Windows の見張り役は `oversee`、端末を閉じるときなどの後始末は `farewell` が担う。Linux では `guard`・`oversee`・`farewell` は何もしない。

### 接続元を判定する

HTTP には `LocalServer` と `connect` を使い、待ち受け前に `clear` で古いソケットを除き、接続を受け付ける前に `protect` で[アクセスを制限する](#設定とソケット)。別スレッドに接続を渡すときは `take`、受信待ちも終わらせるときは `hang_up` を使う。

1. `peer` で接続元（`Peer`）を取得し、`owner` で起動元のジョブ番号を調べる。返答の後も動くジョブは起動した会話に属する。Linux ではセッション ID を使う。
2. **`owner` が `None` でもユーザーとは限らない。** `inside` が真なら[ユーザーの操作として扱わない](api.md#主体別の権限)。Linux では同じ cgroup とその配下が該当する。調べられないときも真になる。Windows では起動元を決められず `inside` が真なら `owner` が `PermissionError` を送出する。
3. `host` を付けた[ユーザーの操作](peers.md#ユーザーの操作)には `personal` で別に確認する。Linux では OS ユーザーと cgroup を調べる。macOS と Windows ではランタイムが起動した処理と、接続元を確認できない処理を除外する。

[ジョブの起動時](../runtime/jobs.py)に PATH の先頭に [runtime/platform/bin/](../runtime/platform/bin/) を加え、`SAGISAWA_SYSTEM_API` でソケットの場所を渡す。Linux と macOS の [`runtime_api`](../runtime/prompts/readme.md) は curl を使う Bash スクリプトで、`xargs` や `subprocess` からも呼べる。

### 外付けコマンド

[設定](operations.md#外付けコマンド)に従って、チャット全体とパートナー各人に、割り当てたコマンドの呼び出し用ファイルを置くフォルダ（`data/runtime/commands/<実行元の名前>/`）を用意する。ジョブの PATH は `runtime/platform/bin/`、割り当て用のフォルダ、同梱の道具、OS の順。どの作業場所からも登録名で呼べる。同じ OS ユーザーが実行ファイルを直接指定して呼び出すことは防げない。

チャットとパートナーでは、割り当てが空でもシェルから呼び出すプログラムは次の環境変数で実行元を識別できる。値は書き換えられるので認証には使えない。

| 実行元 | `SAGISAWA_ROLE_ID` | `SAGISAWA_CONVERSATION_ID` |
|---|---|---|
| チャット C12 | `chat` | `C12` |
| 個体 ID が `sagisawa` のパートナー P3 | `sagisawa` | `P3` |

### ファイルを開く・作業場所を扱う

- [共有鍵](peers.md#鍵)を置く前に `secluded` でフォルダ、使う前に `private` で通常ファイルの権限を調べる。新規作成には `create_private` を使う。`owned` は別の OS ユーザーによる鍵の作成を防ぐ。Windows では管理者として作ってもランタイムの OS ユーザーが読めるため常に真になる。
- `real` は実在するパスを保存された表記で返し、なければ `OSError` になる。閲覧の除外などの比較には `fold` を使う。登録先は `local`、各階層の名前は `nameable`、添付の保存名は `storable` で扱う。既存のファイルを上書きせずに名前を変えるには `rename_new` を使う。あれば `FileExistsError` になる。
- リンクの判定は `linked`、末尾のリンクをたどるかは `open_file` の `follow` で指定する。基準フォルダから各段のリンクをたどらず開くには `open_beneath`、開いたファイルの実際の場所には `location` を使う。
- [閲覧](files.md)では `inspect`・`descend`・`entries` でリンクをたどらずに調査・移動・一覧取得を行う。種類は `kind`、実体の識別は `mark` で調べる。`readable` は一覧で分かる範囲の権限だけを示す。
- フォルダの変更の確定には `sync_folder`、中を作業場所にするプロセスの確認には `occupied` を使う。
- worktree の準備には `create_command`、片付けには `remove_command`、一時ファイルの削除には `remove_tmp_command` を使う。**準備のコマンド文は[作成元のタスクの照合](../runtime/roles.py)にも使う。** 文を変えると既存の worktree が照合できなくなる。
- [ホストの計測](api.md#ホストの計測)には `metrics` を使う。待ち合わせず、前の値を残さない。

### 指示文と CLI を組み立てる

- OS 名は `NAME`、[AI に渡す文書](#差し込みと出し分け)の該当する節は `TRAITS` で選ぶ。macOS では Bash 用の `linux` も含む。シェル MCP の OS だけの引数は `SHELL_FIELDS`、出力の変換は `decode` を使う。
- 引用符で囲んだ実行ファイルの前に `CALL` を付ける。例の二重引用符内に書けない文字を `UNQUOTABLE` で検出し、`UNQUOTABLE_NAMES` で案内する。保存先に含まれていれば設定を受け付けない。
- 実行ファイルは `program` で選ぶ。Linux と macOS は PATH にあることを確かめて名前のまま使う。Windows は PATH の絶対パスから `.exe` を探す。npm の `.cmd` があれば `node_modules` 内の指定候補を探し、どの OS でも、見つからなければ理由と直し方を添えて起動を断る。
- 管理設定の検出には `policies` を使う。Claude の禁止ツールと起動時の照合は `CLAUDE_DENY`・`CLAUDE_STRICT` で指定する。Linux の管理設定と禁止名の一覧は空で、照合もしない。認証先の既定値は `claude_login` で決める。ホスト自身の IP は `addresses` で調べる（IPv4 は 4 バイト、IPv6 は 16 バイト。ゾーンは含めない）。
- Codex に引き継ぐ環境変数は `CODEX_VARIABLES` で選ぶ。認証リンクを作れない理由と直し方は `unlinkable`（作れれば空）、参照先は `link_target` で調べる。Windows の Antigravity も同じ環境変数一覧を使い、`link_folder` で開発者モード不要のジャンクションを作る。

### macOS での動き

- **起動**　保存先かその上のフォルダにランタイムの OS ユーザーだけが入れるようにする（権限 700、許可の ACL なし）。本体・設定・`env/` も同様にするか、ほかの OS ユーザーが書き換えられないようにする。ソケットのパスは UTF-8 で 103 バイトまで。
- **接続元**　ソケットから得たプロセスとその親をたどり、親子関係、セッション、OS が責任を割り当てたプロセス、環境変数の印から会話のコマンドを見分ける。常駐中は launchd の同じジョブのプロセス群（coalition）をユーザーとみなさない。強制終了後も判定できるように番号を `runtime/coalitions.json` に残す。
- **停止**　コマンドが終わると、別セッションに移った子孫も追跡できる限り止める。`open` で開いたアプリは止めない。Python などが別セッションに残した OS 付属のプログラム（`/bin/sleep` など）は追跡できないことがある。常駐では停止時と次の起動時にジョブ内の残りを止めるが、端末から直接起動した場合は残り得る。
- **AI**　Claude と Codex を使える。管理設定のある CLI と Antigravity は起動しない。[ログイン先](#ai-の-cli-の保存先)と[管理設定の検査](#ai-の-cli-への接続)を参照。

### Windows での動き

#### PowerShell と終了コード

会話のコマンドはすべて専用の PowerShell 7 で動かす。`runtime/scripts/<番号>.ps1` に書いて実行し、終了後に消す。プロファイルを読まず、対話入力・更新の案内・テレメトリを止める。

`env/powershell/<版>/` から絶対パスで起動する。ほかのプログラムが同梱の DLL を読み込まないよう、PATH には加えない。見つからない場合はコマンドを断る。破損や不足は [`sagisysctl install`](../sagisysctl/readme.md#登録と起動) で直せる。

| 終わり方 | 続くか | 終了コード |
|---|---|---|
| `exit N` | 終わる | N |
| PowerShell の命令の失敗、`throw`、見つからないコマンド、入力を求める命令 | そこで止まる（`-ErrorAction` か `try` で変えられる） | 1 |
| 構文の誤り | 1 行も動かない | 1 |
| 外部コマンドの失敗 | 続く | 最後に動いた外部コマンドのもの。後に PowerShell の命令だけが続いても残り、別の外部コマンドが成功すると 0 |
| 上のどれもない | — | 0 |

途中の失敗で止めるには `&&` でつなぐ。`git grep` の 1、`robocopy` の 1〜7 など想定内の終了コードを成功として扱うときは、最後に `exit 0` を書く。

- 標準入力・標準出力・標準エラーは、外部コマンドにそのまま渡る。外部コマンドどうしのパイプと `>` も、バイトを変えない。PowerShell が受け取ると（変数への代入、`Select-String` など）UTF-8 として読むので、CP932 で出すコマンドの文は化ける。
- 出力は届いたまま保存し、読むときに UTF-8 でない行を OS の文字コード（日本語なら CP932）で読む。`GET /jobs/{id}/output` は届いたままのバイト列を返す。
- cmd.exe が引数を解釈し直すため、`.cmd` には二重引用符を含む引数を渡せない。
- `runtime_api.ps1` は `SAGISAWA_SYSTEM_PYTHON` に指定されたランタイムと同じ Python で [client.py](../runtime/client.py) を呼ぶ。cmd や `subprocess` から直接は実行できない。

#### 子孫の停止と接続元の確認

- 起動ごとに Job Object を作り、離脱を許さない。停止時もシェルが先に終わったときも、`&` や `start` で切り離した子孫まで終了する。常駐にはタスク スケジューラを使う。
- Store 形式のアプリ（install manager の `py`、`winget` など）は実行エイリアスから起動すると Job Object の外で動く。環境変数 `SAGISAWA_SYSTEM_WITHIN` の印か親子関係で追跡し、一緒に止める。
- ランタイムの強制終了時、Job Object 内の処理は同時に終わる。外に出た処理は見張り役がすぐに止める。見張り役も終了した場合は次の起動時に止める。
- **タスク スケジューラ・WMI・サービスなどに起動を頼んだ処理や、印を消して親が先に終了した処理は識別も停止もできない。** ユーザーの操作と見分けられない（Linux の `systemd-run` と同様）。

ローカルの通信には Windows 10 1803 以降の `AF_UNIX` を使う。ソケットのパスは UTF-8 で 107 バイトまで。[保存先の権限](#設定とソケット)を起動時に検査し、接続ごとに相手のプロセスのハンドルを開いて、同じ OS ユーザーかを確かめる。通常権限のランタイムには管理者の cmd から接続できない。どちらも通常権限で使う。

会話のコマンドは Job Object・印・親子関係から特定する。Job Object の外でも、起動元が分からず印も読めないときや、ランタイムが起動したのにコマンドを特定できないときは接続を断る。

#### 見張り役と再起動

常駐では、端末を閉じたときに後始末ができるよう、仮想環境の `python.exe` を間に挟まずに見張り役とランタイムを起動する。`runtime/main.py` が見張り役として残り、子のランタイムを動かす。`restart` で子が入れ替わり、`status` の PID が変わる。交代中の `status` などは「起動していません」になる。

- [見張り役の変更を反映する手順](operations.md#再起動が必要な変更)は起動方法によって異なる。[常駐](../sagisysctl/readme.md#windows)では `restart` で常駐の入口が変わっていれば新しい入口に引き継ぐ。
- Ctrl+C・Ctrl+Break・端末を閉じる操作・ログオフ・シャットダウンでは、`stop` と違い実行中のコマンドも止める。後の 3 つで OS が待つのは数秒で、間に合わなければ[異常終了](operations.md#異常終了後の復旧)と同じ扱いになる。

## AI に渡す文書

役割の指示（[roles/](../roles/)）と人格（`persona.md`）のほかに AI に渡す文は、機能ごとのフォルダに置く。次の 4 種を要るものだけ、各 1 つまで置く。

| ファイル | 渡し方 | 内容 |
|---|---|---|
| `description.md` | 起動時の一覧に出す | 何ができるか。改行のない 1〜2 文 |
| `instructions.md` | 起動時に全文を渡す | いつ、どう振る舞うか |
| `guide.md` | 絶対パスだけを渡し、使う前に AI が読む | 操作のしかた |
| `readme.md` | 渡さない | 開発文書の入口。その先の構成は自由 |

| 機能 | フォルダ |
|---|---|
| シェル MCP | [mcps/shell/](../mcps/shell/) |
| ランタイムの操作・Chrome・computer_use・配信 | [runtime/prompts/](../runtime/prompts/) の下に 1 つずつ。`readme.md` は[直下の 1 つ](../runtime/prompts/readme.md)にまとめる |
| [外付けコマンド](operations.md#外付けコマンド) | 設定フォルダの `commands/<登録名>/` |

[documents](../runtime/documents.py) が読み、[instructions](../runtime/conversations/instructions.py) が役割・権限・割り当てから渡す機能を決めて並べる。一覧に出す機能と渡す順番はコードで決め、文書では変えられない。`description.md` がない組み込みの機能は一覧に出ず、ガイドも案内されない。

- **ランタイムの操作**（`runtime_api/instructions.md`）は `<!-- listing -->` で分かれる。前半は役割の指示と並べ、レビュワーには渡さない。後半は登録プロジェクト・外付けコマンドの一覧と、PC の操作に共通の安全上の指示で、全員に渡す。続けて外付けコマンド、PC の操作の順に、各機能の `instructions.md` を置く。
- **シェル MCP** の文書は、指示を作成者が決める名無しにも届くように、ツールの説明として渡す。`description.md` はツール名の見出しで分け、`instructions.md` は `shell` の説明に続ける。
- 組み込みの文書は使うたびに読む。`runtime_api/instructions.md` の後半と、各機能の説明・指示、`shell` の説明が変わると、続いている会話にも次の発言で知らせる。ガイドの場所が変わったときも同じ。ほかの部分は新しい会話と、パートナーの再接続から変わる。外付けコマンドの `description.md` と `instructions.md` は起動時に読む。

### 差し込みと出し分け

`description.md` と `instructions.md`、`roles/` の文で使える。`guide.md` は AI がそのまま読むので使えない。

`{{名前}}` は次の値に置き換わる。決まっていない名前は、そのまま残る。

| 名前 | 値 |
|---|---|
| `guide`・`description` | 同じ機能のガイドの絶対パス・説明。`roles/` では使えない |
| `data`・`python` | 保存先・Python を呼ぶコマンド |
| `host`・`peers` | このホストの名前・つなぐ別のホストの名前 |
| `projects`・`commands`・`features` | 登録プロジェクトと外付けコマンドの JSON・使える機能の説明とガイドの一覧。`runtime_api/instructions.md` の後半だけ |

`<!-- 名前 … -->` だけの行から次の印までは、名前がすべて当てはまる会話だけに渡す。`!名前` は当てはまらないことを表す。`<!-- end -->` から後は全員に渡す。

| 名前 | 当てはまる会話 |
|---|---|
| `linux`・`macos`・`windows` | その OS。`linux` は macOS にも当てはまる |
| `chat`・`partner`・`supervisor`・`worker`・`reviewer` | その役割 |
| `shell`・`web_search`・`generate_image` など | [許可したツール](#ツールの権限) |
| `link` | 別のホストとつないでいる |
| `commands` | 外付けコマンドを割り当てた（後半から） |
| `pc`・`chrome`・`computer_use`・`streaming` | PC の操作と、そのうちの機能を使える（後半から） |

シェル MCP の文書で使えるのは、OS の名前と `guide`・`description`・`python` だけ。

## ツールの権限

HTTP から起動する会話では、[ランタイム](../runtime/conversations/manager.py)が役割と対応 AI に応じてツールを許可する。シェルと画像の閲覧には[シェル MCP](../mcps/shell/readme.md)、Web 検索・読み込みと画像生成には AI の内蔵ツール、動画認識と音声生成には OpenAI のアプリを使う。

| ツール | 対応 AI | チャット・統括・ワーカー | パートナー | レビュワー | [名無し](api.md#名無しの使い方) |
|---|---|---|---|---|---|
| シェル・画像を開く（`shell`・`output`・`open_image`） | すべて | 可 | 可 | 可 | 不可 |
| Web 検索（`web_search`） | すべて | 可 | 可 | 可 | 指定時 |
| Web の読み込み（`web_fetch`） | Claude・Codex | 可 | 可 | 可 | 指定時 |
| 画像生成（`generate_image`） | Codex・Antigravity | 可 | 可 | 不可 | 指定時 |
| [動画認識](#codex-の接続)（`view_video`） | Codex | 不可 | 可 | 不可 | 不可 |
| [音声生成](#音声生成)（`generate_audio`） | Codex | 不可 | 可 | 不可 | 不可 |

名無しの「指定時」は `tools` に含めた場合だけ許可する。省略すると空になる。

**許可表だけでは防げない操作がある。**

- レビュワーには閲覧に限るよう指示する。シェル自体は他の役割と同じ権限で動き、登録先の外での操作や書き込みもできる。[ランタイム API の制限](api.md#主体別の権限)（GET とホスト間のコピーのみ）はシェルで実行するコマンドには及ばない。
- **Antigravity では許可しなくても Web 検索と画像生成を止められない。** `tools` を省いた名無しでも会話の内容が検索語として外部に出る可能性がある。レビュワーも画像を生成できる。[Windows での制約](#windows-での-antigravity)も参照。
- ジョブと出力は `shell` を使える全会話が読める。コマンドと出力に秘密を含めない。実行元のプロセスで [`runtime_api` の権限](api.md#主体別の権限)が決まる。

新規起動・[再開](operations.md#会話の再開)とも利用者の設定から隔離し、[専用の保存先](#ai-の-cli-の保存先)を使う。

- 新規起動には、設定から隔離でき、全役割の必須ツールを提供できることが必要。Web の読み込み・画像生成・動画認識・音声生成は対応する AI にだけ渡すため、必須に含めない。
- この条件を満たさない場合や、管理設定などが起動を妨げる場合は `GET /capabilities` の `http` が偽になり、新規起動を断る。
- 再開時は現在の許可と以前の許可に共通するツールに限る。

### 音声生成

Codex のパートナーには、効果音・環境音・歌のない音楽を 1 回 180 秒まで頼める。利用回数には制限がある。音が鳴るタイミングは指定からずれることがある。歌や読み上げ、声の複製、特定のアーティスト風の音楽は作れず、手持ちの音声も入力できない。

- OpenAI の Sound には、生成した音と送った説明文がユーザーの非公開の履歴に残る。保存期間と削除方法は不明。
- 手元では、パートナーが WAV を会話の作業場所に保存する。CLI の会話記録とランタイムの実行記録には、説明文・Task ID・一時的なダウンロード URL が残る。音声データ自体はこれらの記録に含まれない。

### Web 検索と URL の読み込み

検索語と URL は外部に送られ、読んだ文は会話に入る。

| AI | 検索 | URL を開く場所 | サーバー内の宛先 |
|---|---|---|---|
| Claude | 内蔵の `WebSearch` | CLI が動くホスト（`WebFetch`） | 別名で接続が届き得る。下記の制約あり |
| Codex | 内蔵の Web 検索 | OpenAI 側（検索と同じツールの機能） | 届かない |
| Antigravity | 内蔵の `search_web` | 使えない（下記） | — |

- Claude の `WebFetch` は、全役割で `localhost`・`127.0.0.1`・`0.0.0.0`・`[::1]`・`169.254.169.254` と、ホスト自身の IP を起動引数で拒否する。
  - ホスト自身の IP は、CLI を起動するたびにネットワークインターフェースから調べる。起動後に変わった IP は次の起動から拒否する。調べられなければランタイムのログに残し、固定の拒否先だけで起動する。
  - 名前での拒否なので、NAT の外側の IP や、同じ宛先を指す別の名前には接続が届く。
  - `http` の URL も `https` に上げて証明書を確かめるので、内部の HTTP サービスの内容は読めない。別のホストへの転送は自動ではたどらず、開き直しても同じ検査を受ける（2.1.356 で確認）。
  - 残る危険は、ポートが開いているかをエラーの違いから推測されること。
  - **内部に正しい証明書を持つ `https` を置くときや、送信元 IP で許可する入口を足すときは、レビュワーを含む全役割から読めないかを見直す。**
- Codex では検索とページを開く機能を別々に許可できない。両方を許可した会話でだけ有効にする。
- Antigravity は URL 読み込みに未対応。対応後もサーバー内の宛先への到達性を確認してから許可する。
- どれもプランの利用枠を使う。

## AI の CLI への接続

Windows では npm で入れた CLI も実行ファイルを直接起動し、指示文と発言は標準入力で渡す。コマンド行の長さの上限（約 32,000 字）には当たらない。

CLI の版だけを理由に起動を断ることはない。起動できなければ返答に理由を出す。表の統括の AI については `status` でも起動を妨げる条件を確認できる。表がまだなければ、[最初の統括の AI](operations.md#最初の統括の-ai) を選べない理由が出る。

[macOS](../runtime/platform/macos/__init__.py) と [Windows](../runtime/platform/windows/__init__.py) では、次の管理設定を検出すると該当する CLI を起動しない。設定を自動では消さない。Claude は `--safe-mode` でも管理設定が残り、権限が変わったりフックが動いたりする。

| CLI | macOS | Windows |
|---|---|---|
| Claude | `/Library/Application Support/ClaudeCode/` の下記 3 項目、管理対象の `com.anthropic.claudecode.plist` | `C:\Program Files\ClaudeCode` の下記 3 項目、HKLM・HKCU の `SOFTWARE\Policies\ClaudeCode` の `Settings` |
| Codex | `/etc/codex/` の `requirements.toml`・`config.toml`・`managed_config.toml`、管理対象の `com.openai.codex.plist` | `%ProgramData%\OpenAI\Codex` の `requirements.toml`・`config.toml` |

Claude の 3 項目は `managed-settings.json`・`managed-settings.d`・`managed-mcp.json`。macOS の plist は `/Library/Managed Preferences/` の直下と、その中の OS ユーザー名のフォルダを調べる。Antigravity は [Windows 独自の検査](#windows-での-antigravity)があり、macOS では起動できない。

### Claude の接続

[Claude Code](../runtime/adaptors/claude/) には `--tools` で許可した内蔵ツールだけを指定する。Windows では次の検査も行う。

- 既定の PowerShell・Glob・Grep を名前でも拒否する。
- 起動後に届く一覧に許可以外のツールがあれば、名前を標準エラーに出して会話を止める。許可したツールにしか働かない `EndConversation` と `ToolSearch` は検査から除く。

### Codex の接続

[Codex](../runtime/adaptors/codex/) は内蔵シェルを無効にし、許可のない Web 検索と画像生成も無効にする。CLI のサンドボックスが読み取り専用でネットワーク接続もできないことを確認し、承認要求を拒否する。外部 MCP は、`view_video` または `generate_audio` の権限がある会話で `codex_apps` だけを許可する。**ランタイムが実行するコマンドにはこの制限は及ばない。**

- シェル MCP の名前に名前空間を付けない。`shell` は内蔵の `exec_command`・`shell_command` と重ならない。再開時に CLI が以前のツールを提示しても、今回許可されていない呼び出しはシェル MCP が拒否する。
- どちらかの権限がある会話には、会話の作業場所を起点とするローカル実行環境を 1 つ渡す。作業場所の `AGENTS.md` は指示として読ませない。`apply_patch` で書き込もうとすると承認要求になり、ランタイムが拒否する。どちらの権限もない会話では `environments` は空で、`apply_patch` は実行環境がないため失敗する（CLI 0.180.0 で確認）。
- `codex_apps` では、`view_video` で `video_understanding.get_metadata` と `video_understanding.video_view` を、`generate_audio` で `sound.generate_audio` と `sound.get_audio_result` を有効にする。ほかのツールは無効にするが、MCP のリソースとして公開の手順書を一覧・閲覧できる。確認した一覧に利用者のデータはなかった。
- [動画認識](streaming.md#codex-で動画を確認する)で受け取った画像と音声は、[CLI の会話記録](#ai-の-cli-の保存先)と[ランタイムの実行記録](#ツールの入出力の記録)に残る。音声生成で残る記録は[音声生成](#音声生成)を参照。
- 複数エージェントの機能は無効を指定しても残る。レビュワーも子を起動できるが、子にはシェル MCP も実行環境も渡らない（0.177.3 と 0.180.0 で確認）。動画認識と音声生成の権限が子に引き継がれるかは、どちらも未確認。

生成した画像は CLI が `conversations/codex/generated_images/<セッション ID>/` に保存する。ランタイムは控えを作業場所の `generated/` に同じ名前で置く。プランの利用枠の消費は、画像のない同様の返答の平均 3〜5 倍で、画質や大きさによって変わる（[公式の説明](https://developers.openai.com/codex/pricing)）。

### Antigravity の接続

[Antigravity](../runtime/adaptors/agy/) は会話の作業場所とは別の一時ディレクトリで起動し、作業場所の設定を読ませない。[CLI の保存先](#ai-の-cli-の保存先)は同じシステムのほかの Antigravity の会話とも共有する。

- Linux では会話・モデル一覧・利用枠・MCP 一覧のすべてで `bwrap` を使い、利用者の設定・フック・スキルを隠す。CLI に見せるファイルシステムは状態のフォルダや一時作業場所などを除いて読み取り専用にする。
- 内蔵のコマンド実行、URL の読み込み・ダウンロード・実行、ファイルの読み書きを拒否し、外部 MCP がないことを確かめる。例外は `open_image` を許可したときの `brain/` の読み取り。存在しない場所や起動後にできた拒否リスト外の場所を読むと返答ごと失敗し得る。
- シェル MCP を使うときは `listen` で中継からの接続を 1 回だけ受け付ける。Linux では所有者専用のフォルダにソケットを置き、Windows では `accept` で別の OS ユーザーを拒否する。
- [検索と画像生成](#ツールの権限)に加え、`self` のサブエージェント・`swarm`・`schedule` の利用を禁止する設定も確認できていない。
- 生成画像は CLI からは `~/.gemini/antigravity-cli/brain/<会話>/` に見える。コマンドでは `<保存先>/conversations/agy/brain/<会話>/` から作業場所に写す。経過の `generate_image` は生成を担うサブエージェントの起動までの成否を示す。

#### Windows での Antigravity

**Windows での隔離は Linux より弱い。** Windows には `bwrap` がなく、OS 側ではファイルへの書き込みもコマンドの実行も制限しない。これらを防ぐのは CLI の拒否設定だけである。CLI の不具合や更新で拒否設定が効かなくなると、レビュワーを含むどの会話の AI も、ランタイムの OS ユーザーの権限でファイルを読み書きし、コマンドを実行できる。

以下の動作を確認したのは agy 1.6.4。**更新で拒否設定やフックが効かなくなっても、起動時に検知できず自動では止まらない。** 更新後は任意で `py -V:3.14 sagisysctl\setup\check.py --ai` を実行し、フックが読まれるかを確かめられる。

**ホームと設定**

- 会話や照会のたびに `runtime/a-*/` に空のホームを作り、`USERPROFILE`・`HOME`・`APPDATA`・`LOCALAPPDATA`・`TEMP` などの参照先をその中に設定する。普段の `%USERPROFILE%\.gemini` と `.agents` は CLI のホームとして使わない。
- 会話では一時ホームの `.gemini\antigravity-cli` を `<保存先>/conversations/agy/` へのジャンクションにする。後片付けではジャンクションだけを削除し、リンク先は残す。
- `conversations/agy/` にある `settings.json`・`keybindings.json`・`mcp_config.json`・`hooks.json`・`skills/`・`plugins/`・`agents/`・`rules/` は会話の起動のたびに削除する。
- 拒否する項目は Linux と同じ。コマンド行の長さが上限を超えないよう、設定はファイルで渡す。`open_image` を許可する場合は、読み取りを許可する `brain/` をジャンクション経由のパスと実際のパスの両方で指定する。ほかのドライブの読み取りも拒否する。
- `%ProgramData%` か `C:\Program Files` の下に `Antigravity\admin_settings.json`（全 OS ユーザーに適用される管理設定）があれば起動しない。この 2 か所は公式の説明に記載がなく、実行ファイル内の名前から推定した。

**ログインと更新**

- ログイン情報はコピーしない。CLI が Windows の資格情報マネージャーから直接読み出して更新するため、普段の `agy` と同じログイン情報を使う。
- 普段のホームの `.gemini\antigravity-unified-session` を確認し、一時ホームにもこの空ファイルを作る。CLI が資格情報マネージャーを読むのは、このファイルがあり `SSH_CONNECTION` がないときだけ。公式の説明にはなく更新で変わり得る。
- 会話や照会のたびに `agy login --status` の終了コードだけでログイン状態を確認する（上限 20 秒）。確認できなければ理由を表示して起動を中止する。出力にはメールアドレスが含まれるため破棄する。
- 鷺沢システムが起動する CLI では自動更新を `AGY_CLI_DISABLE_AUTO_UPDATE` で止める。更新は[ユーザーが行う](../sagisysctl/readme.md#antigravity-の更新)。

**拒否設定とフックの限界**

- CLI の拒否設定で、内蔵ツールによるコマンドの実行（PowerShell と `cmd`）、ファイルとフォルダの読み取り、書き込みと編集、`run_workflow` によるスクリプトの実行を拒否できる。`self` のサブエージェントと `swarm` の子もこの拒否設定を引き継ぐ。
- **自作の型のサブエージェントが拒否設定を引き継ぐかは未確認**なので、型を作る `define_subagent` を禁止する。CLI の拒否設定では `define_subagent` を指定できないため、一時ホームの `.gemini\config\hooks.json` でフックを設定して拒否する。
- フックが失敗すると `define_subagent` の実行を防げない。実行が会話の経過に表示されたら、ランタイムがその会話を停止する。子の会話内での実行は経過に表示されないため、子の会話で実行を防ぐ手段はフックだけである。
  - フックなしで停止を確認できたのは 2 回だけ。型の作成と子の起動を同じ応答で並べて呼ぶ場合は未確認で、子がツールを使う前に止まる保証はない。
  - 拒否設定のファイルが壊れているか、フックなどを書き込めなければ起動しない。ただし、CLI がフックを実際に読んだかは起動時に確認していない。
- CLI の拒否設定はシェル MCP のコマンドには及ばない。実行中の会話のホームにある設定も書き換えられる。
  - 実行中の会話のホームにある `hooks.json` は、書き換えるとその場で効く。`define_subagent` を拒否するフックも外せる。拒否設定のファイルを書き換えても、起動時の設定でファイルの読み取りが拒否され続けることは確認した。
  - 同じ OS ユーザーで動くため、ほかの会話のホームも書き換えられる。一時ホームへの変更は次の起動には残らない。ただし、`conversations/agy/` の `builtin/` や `brain/` などは起動時に削除しないため、そこへの書き換えは残る（Linux も同じ）。

## モデルの候補と利用枠、復旧時刻の取得

[モデル候補](../runtime/catalog.py)と[利用枠](../runtime/quotas.py)は操作ループの外で照会する。CLI への照会は Claude・Codex が 30 秒、Antigravity が 60 秒まで。Windows の Antigravity では別にログインの確認がある。停止にも数秒かかることがある。

照会で発言を送ったり会話記録を作ったりせず、失敗理由や CLI の出力は返さない。[候補](api.md#画面に出す候補)は SQLite に、[利用枠](api.md#ai-の利用枠)の控えは RAM にだけ残す。Claude の利用枠照会は CLI の文書にない要求に依存し、更新で失敗し得る。課金設定などを含む応答は保存もログ出力もしない。

[発言ごとの復旧時刻](operations.md#利用上限で返答が止まったとき)には、使い切った枠のうち未来の最も遅い時刻を使う。不明なら `null`。

- Claude・Codex は返答成功でその発言開始前の枠を除く。連続して上限に達した場合は前の通知も使う。
- Antigravity は失敗応答を受けたときに利用枠を照会する（上限 30 秒）。指定モデルの枠を一意に特定でき、復旧前か時刻不明で使い切っていれば `limit` と推定する。別の原因の失敗も含み得る。照会失敗や時間切れでは `failed` になる。

## 利用ファイルパスリスト

[環境のルート](operations.md#設定)直下の `data/`を「保存先」と呼ぶ。以下のパスは保存先からの相対パス。ランタイムが使う場所は[用途と番号](../runtime/places.py)で決まる。

| 場所 | 用途 | 保持期間 |
|---|---|---|
| `workspaces/partners/<id>/` | [パートナー](operations.md#パートナー)ごとの作業場所 | 無効にしても残し、会話を新しくしても引き継ぐ |
| `workspaces/chats/C<番号>/`・`workspaces/supervisors/SV<番号>/`・`workspaces/anonymous/AN<番号>/` | チャット・統括・名無しの作業場所 | 原則残す。[空の場合の例外](#作業場所とタスクのファイル)あり |
| `workspaces/tasks/T<番号>/` | 成果物と資料 | 片付け時に空なら削除 |
| 上記の各フォルダ直下の `files/` | [ユーザーの添付](#ジョブの出力と添付) | 残す |
| `workspaces/peers/<ホスト名>/` | [ホスト間のコピー](files.md#コピー元と保存先)で相手が使う場所 | 相手のタスクの片付け後も残す |
| `workspaces/user/` | 会話の外でユーザーがコピーに使う場所 | 残す |
| チャット・パートナーの作業場所の `streaming/history/` | [配信の履歴から取り出したファイル](streaming.md#何がいつ消えるか) | 保存から 7 日経過後、次の取り出しかランタイム起動時に削除 |
| `tmp/T<番号>/` | ワーカーとレビュワーの作業場所 | **完了・取りやめ後の片付けで中身ごと削除** |
| `conversations/<AI>/` | [会話を再開するための CLI の記録](#ai-の-cli-の保存先) | ランタイムは記録を自動削除しない |
| `runtime/state.sqlite3` | [ランタイムの記録の正本](#sqlite-に保存する記録) | 残す |
| `runtime/outputs/`・`runtime/files/`・`runtime/details/` | [ジョブの出力と添付](#ジョブの出力と添付)、[ツールの入出力](#ツールの入出力の記録) | 完成分は残す |
| `runtime/user/github.json` | [ユーザーの名前と画像](#ユーザーの名前と画像の取得) | 次の起動で更新。アカウントが替わると前のものは残さない |
| `runtime/commands/` | [外付けコマンド](#外付けコマンド)を呼び出すファイル | 起動時に作り直す |
| `runtime/` 内の[ソケット](#設定とソケット)・[一時ディレクトリ](#接続用の一時ディレクトリ) | 操作・接続・照会 | 停止時または利用終了時に削除 |
| `trial.json` | 任意の試行で送った依頼の監視 | 新しい試行で上書き |

### 設定とソケット

**保存先はほかの OS ユーザーが入れない場所に置く。** 依頼・指示文・作業ファイル・コマンド・出力・添付には秘密が入り得る。記録やフォルダは OS の既定の権限（POSIX では umask）で作り、個別に権限を絞らない。

- Linux ではホームの権限で守る。起動時に保存先の権限を検査しない。
- macOS では[保存先かその上のフォルダの権限と ACL](#macos-での動き)を起動時に検査する。
- Windows では保存先の権限をランタイムの OS ユーザー・SYSTEM・Administrators に絞る。コード・設定・`env/`も他人が書き換えられないようにする。条件を満たさなければ起動を断る。[検査](../runtime/platform/windows/files.py)では所有者と ACL を調べ、Windows の TrustedInstaller も信頼する。

ランタイムは `config/system.toml` を読み、設定を書き換えない。[常駐の記録とログ](../sagisysctl/readme.md)は `data/service/`、AI 用の GitHub 認証は `secrets/gh/`、共有鍵は `secrets/link/` に置く。

`runtime/` は必要に応じて作り、停止後も残す。再起動中もロックで二重起動を防ぐ。次のソケットはすべて停止時に削除する。Linux と macOS では所有者専用（`0600`）にし、[Windows](#子孫の停止と接続元の確認)ではフォルダの権限と接続元の検査で保護する。

- `runtime/control.sock` は CLI の操作用。再起動時は Linux と macOS で引き継ぎ、Windows で作り直す。
- `runtime/chrome.sock` は [Chrome との接続](chrome.md#接続の仕組み)用。macOS と Windows で使い、再起動時に作り直す。
- `runtime/computer_use.sock` は [`computer_use`](computer_use.md#導入と設定) の操作プログラムとの接続用。Windows だけで使う。ランタイムが操作プログラムを起動するたびに作り、そのプロセスからの接続だけを受け付ける。接続が成立したらすぐに削除する。Child Session を表示するウインドウや操作役とは、同じ OS ユーザーだけがつなげる名前付きパイプ（`sagisawa-computer_use-…`）で話す。
- `runtime/api.sock` は HTTP API 用。**任意のコマンドを実行できる入口**で、再起動時は全 OS で作り直す。

### 控えの取り方と復元

**復元すると、控えを取った後の記録は失われる。** ランタイムの履歴だけでは AI の文脈は戻らない。CLI の記録や添付も同じ時点のものをそろえる。

#### 控えを取る

1. [ランタイムを停止する](operations.md#起動と停止)。
2. 次の一式を写す。**リンクはリンクのまま写す。** 特に `conversations/codex/auth.json` は普段の認証ファイルへのリンクになっている。

   - `runtime/state.sqlite3` と、あれば `runtime/state.sqlite3-wal`。**未反映の変更を含む `-wal` だけを削除・移動しない。**
   - `runtime/outputs/`・`runtime/files/`・`runtime/details/`
   - `conversations/`・`workspaces/` と、あれば `tmp/`

#### 復元する

1. [ランタイムを停止する](operations.md#起動と停止)。
2. 復元先に[控えの対象](#控えを取る)があれば、既存の一式をまとめて別の場所に退避する。**既存の記録に控えを上書きして混ぜない。** 控えの取得後にできた `runtime/outputs/<番号>` が残ると、復元後に同じジョブ番号を使うコマンドが起動できない。
3. 控えの一式を元と同じ絶対パスの保存先に、リンクはリンクのまま戻す。`runtime/details/` がなくても起動できるが、ツールの入出力が読めなくなる。
4. 保存先が変わる場合は[保存先を移す手順](operations.md#保存先を移す)に従い、起動前に **`conversations/codex/state_*.sqlite*` の索引だけを削除するか別の場所によける**。残すと Codex の会話を再開できない。
5. [保存先の権限](#設定とソケット)を確かめ、[`install`](../sagisysctl/readme.md#登録と起動) で実行環境をそろえる。停止中なら `sagisysctl start` で起動する。

### 作業場所とタスクのファイル

HTTP から起動した会話では、[一覧](#利用ファイルパスリスト)の作業場所が相対パスの基準になる。起動・再開時に不足分を作る。途中のフォルダがリンクに置き換わっていれば断る。

- チャット・統括・名無しでは、起動に失敗したか最初の発言の処理前に終了した場合に限り、空の作業場所を消す。処理開始後は CLI に未送信でも残す。
- `generated/` は [Codex の生成画像](#codex-の接続)の控え。最初の生成時に作り、作業場所と一緒に残すか消す。
- 直下の `files/` は[ユーザーからの添付](#ジョブの出力と添付)用に空けておく。AI の成果物は置かず、`POST /self/attachments` でも渡さない。

初期指示文には統括なら `projects` と `subprojects`、ほかの役割には `projects` だけを載せる。名無しには役割の指示文を渡さない。シェルを使う会話には、次の発言で作業場所・保存先・登録一覧・`shell` の説明の変更を知らせる。伝えた記録がない項目も対象になる。返答が届くまでは未通知として扱い、その後は繰り返さない。最初に渡した指示文は変えない。

#### タスクを片付ける

同じタスクのワーカーとレビュワーは `tmp/T<番号>/` と `workspaces/tasks/T<番号>/` を共有する。起動失敗や会話終了ではどちらも消さない。

1. 設計案・計測結果・素材・レビュー記録・依頼文・有料 API 出力など、残すものを `workspaces/tasks/T<番号>/` に置く。**`tmp/T<番号>/` は中身ごと消える。worktree の片付けが失敗しても消え得る。**
2. 完了・取りやめ後、担当統括か表の統括が `POST /tasks/{id}/cleanup` を呼ぶ。次のいずれかに該当すれば、何も消さずに断る。

   - タスクの会話やコマンドが稼働中。
   - 別の未完了タスクが同じ枝と作業場所を使っている。
   - `tmp/T<番号>/` までの途中がリンクなどに置き換わっている。
   - 対象の worktree や一時フォルダ内を作業場所にするプロセスがある。

3. worktree と一時ファイルは別々のジョブで片付ける。受付後に[各終了コード](api.md#コマンドの履歴)を確かめる。

一時フォルダ内のリンクはたどらず、リンクだけを消す。成果物のフォルダは空なら消す。worktree での注意点は次のとおり。

- 未保存の変更と未マージのコミットは残す。Git が無視するファイルも既定では一覧を出して止まる。中身を確認した後だけ `discard_ignored` を指定する。
- Windows では Git の登録が消えても、使用中のファイルなどでフォルダを消し切れないことがある。この場合は枝を削除し、残った場所を示して非ゼロで終わる。原因を除いて `cleanup` をやり直すと残りを消せる。

### AI の CLI の保存先

`conversations/<AI>/` は最初の会話の起動時に作り、同じ AI の全会話で共有する。普段使いの CLI の会話とは分ける。会話本文・開いた画像・認証情報へのリンクを含むため、`POST /self/attachments` では渡せない。起動失敗、発言を渡す前の終了、`cleanup` でも記録は消さない。

#### Claude Code

`conversations/claude/` を `CLAUDE_CONFIG_DIR` に指定し、普段の設定を読ませない。`projects/sagisawa/<セッション ID>.jsonl` に会話、同名のフォルダに長い出力などを残す。保存期間は CLI 既定の 30 日から 36500 日に延ばす。

ログインと更新ロックは `CLAUDE_SECURESTORAGE_CONFIG_DIR` で普段の保存先を共有する。リンクは作らない。値は次の順で決める。

1. 起動元の `CLAUDE_SECURESTORAGE_CONFIG_DIR` が空でなければ、その値を使う。
2. 次に、起動元の `CLAUDE_CONFIG_DIR` が空でなければ、その値を使う。
3. どちらも空なら Linux は `~/.claude`、Windows は `%USERPROFILE%\.claude` を使う。macOS は空文字を渡し、普段のキーチェーンを使う。

`CLAUDE_SECURESTORAGE_CONFIG_DIR` は CLI の文書にない。更新で使えなくなると、普段の `claude` は使えても鷺沢システムの Claude はすべて認証エラー（`reason` が `auth`）になる。記録は消えない。復旧方法は次のどちらか。

- `~/.local/bin/claude` のリンクを、`~/.local/share/claude/versions/` に残る前の版に戻す。次に起動・再開する会話から効く。
- `CLAUDE_CONFIG_DIR=<保存先>/conversations/claude claude` を端末で開き、`/login` で鷺沢システム専用にログインする（公式の方法）。[接続処理](../runtime/adaptors/claude/__init__.py)の `_environment` から `CLAUDE_SECURESTORAGE_CONFIG_DIR` の指定を外す。

#### Codex

`conversations/codex/` は Codex の `CODEX_HOME`。普段の `~/.codex` の設定は読ませない。会話の記録（`sessions/<年>/<月>/<日>/rollout-*-<セッション ID>.jsonl`）と、その索引・ログ・モデル一覧、生成した画像（`generated_images/`）などを CLI が保存する。発言を渡さずに終えた会話の記録は、CLI が作らない。

- **索引 `state_*.sqlite` は記録の絶対パスを持つ。** [保存先を変えた場合](#復元する)は索引を外し、`sessions/` を残す。再開時に CLI が記録から索引を作り直す。
- 複数の Codex のプロセスが同時に使う。同じ会話を二重に開くと、後の方は CLI が断る。会話をまたいで内容を参照する CLI の機能（`memories`）は無効にする。
- `conversations/codex/auth.json` は起動元の `$CODEX_HOME/auth.json`（既定は `~/.codex/auth.json`）へのシンボリックリンク。ランタイムは参照先の認証ファイルを作成・削除しない。CLI が更新するとリンクは残り、元のファイルが書き換わる（0.180.0 で確認）。
- 別のファイルや参照先の異なるリンクがあれば上書きせず起動を断る。Windows で開発者モードが無効など、リンクを作れない場合も理由と直し方を出して起動を断る。写しは作らない。

#### Antigravity

`conversations/agy/` は Antigravity の状態のフォルダ。Linux の会話では `bwrap` の中でだけ、普段の `~/.gemini/antigravity-cli/` の位置に丸ごと重ねる（Windows では[空のホームからのジャンクション](#windows-での-antigravity)）。会話の記録（`conversations/<セッション ID>.db`、`brain/<セッション ID>/` など）・一覧（`conversation_summaries.db`）・ログなどを CLI が保存する。

- **会話だけを差し替えて普段の一覧を共有すると、一覧から普段の会話が消える。** 一覧の DB と `-wal`・`-shm` も含めて分ける。
- Linux では、普段の `antigravity-oauth-token*` を読み取り専用で重ねる。同名の空ファイルは目印で、認証情報を含まない。更新時の保存失敗はログに警告が残る。更新は接続内だけで有効で、元の認証は失効せず普段の CLI でも同時に更新できる。
- Windows では普段の CLI と同じ資格情報マネージャーを使う。[一時ホーム、ログインと起動時に消す設定](#windows-での-antigravity)を参照。

### SQLite に保存する記録

`runtime/state.sqlite3` はランタイムだけが排他で開く正本。停止・再起動、会話終了、返送、タスク完了・取りやめ後も自動削除しない。依頼・指示文・途中の文・追加指示・コマンドなどに秘密が入り得る。

- **会話**　統括の番号と次の AI、パートナーの `id` と現在の会話の対応、モデル候補、会話の設定・セッション ID・停止の指定・使用量・題・リンク・アーカイブ状態・[ユーザーの対応待ち](api.md#ユーザーの対応待ち)を記録する。文脈の再開には [CLI の記録](#ai-の-cli-の保存先)も要る。
- **発言**　履歴・経過・返送状況のほか、AI に渡した[指示文・ツールの定義](api.md#起動時の指示文)と[発言に添えた文](api.md#発言に添えた文)（添付の名前と保存先を含む）を残す。[付加情報と返答の印](api.md#発言の付加情報と返答の印)は発言と同じ行に残す。
- **Chrome**　最後に操作の接続をした Chrome のプロファイルの番号を保存し、ランタイムの停止中に[止められた](chrome.md#止める再開する)ときに許可待ちを終える。接続と停止の選択は拡張機能がプロファイルごとに保存する。
- **computer_use**　ユーザーが選んだ接続・停止の状態とアプリごとの許可、ユーザーが止めた配信の番号、結果が会話に届いていない操作の印（内容のハッシュ）を保存し、再起動後も引き継ぐ。
- **配信**　管理ホストは各配信の設定と停止状態、各ソースの取得元と依頼した会話、ウインドウの識別情報（ハンドル、プロセスの番号と開始時刻など）を `streaming` の 1 行にまとめて保存する。[再起動後の再開](streaming.md#再起動した後)に使う。映像・音声の履歴、SDP、視聴者の接続は保存しない。
- **タスクと登録**　依頼・作業条件・質問・報告を記録する。[登録変更後の片付け](operations.md#登録と実行上限の変更)には作業条件登録時のパスを使う。削除を保留した登録を再起動後も同じ表に残すため、最後に反映した `subprojects` の登録名一覧もタスクとは別に保存する。
- **実行と通信**　ジョブ、通知状況、添付情報、イベント、[別のホスト](peers.md#保存と再送)との依頼と返事（本文を含む）を残す。[出力と添付の本文](#ジョブの出力と添付)は別ファイルに置く。

### SQLite の関連ファイル

- `runtime/state.sqlite3-wal` は正本に未反映の変更を含む。正常な停止・再起動時に SQLite が削除する。異常終了後に残った場合は次の起動時に読み込むため、単独で削除・移動しない。
- `runtime/state.sqlite3.new` と `.new-journal` は初回作成中の一時ファイル。作成中に異常終了したら次の作成時に削除して作り直す。

[store](../runtime/store.py) は以前の出力や `-wal` があるのに正本がない場合、空の正本を作らず起動を断る。

### ジョブの出力と添付

出力と添付には秘密が入り得る。完成分は会話終了・停止・再起動後も自動削除しない。

- `runtime/outputs/<番号>` はジョブの標準出力・標準エラー。
- `runtime/files/<ID>` は AI が渡したファイルの控え。異常終了で DB に載らなかった完成分も残す。添付の受信やホスト間のコピーで書きかけの `<ID>.new` は次の起動時に削除する。
- ユーザーの[添付](api.md#会話への添付)は上表の `workspaces/` 側の `files/<保存名>` に置き、タスク内では共有する。途中がリンクなら読み書きを断る。保存名は安全性や重複回避のため元の名前と異なる場合がある。

### 返答の経過の記録

生成途中の断片は RAM にだけ置き、確定した経過は [SQLite](#sqlite-に保存する記録) に残す。[返答の経過](api.md#返答の経過)に時刻・記録内容・上限・異常終了時の扱いをまとめた。 [ツールの入出力](api.md#ツールの入出力)は次のファイルに分ける。

### ツールの入出力の記録

`runtime/details/<会話 ID>/` に保存し、会話終了・停止・再起動後も自動削除しない。

- `<発言>-<番号>.jsonl` は 1 回の実行の記録。32,768 字以上の文字列は `blobs/<SHA-256>` に分け、同じ会話の中では重ねて残さない。会話のフォルダの外は参照しない。
- **コマンド・検索語・読んだ内容・画像などの秘密が、伏せずに入る。** [ツールの入出力の専用 API](api.md#ツールの入出力) はユーザーだけが使える。公開範囲にある記録は、ほかの会話や別のホストからも[閲覧 API](files.md#公開範囲) で読める。同じ OS ユーザーはファイルを直接読める。
- 増える量の目安は、1 日にコマンド 3,500 件と画像 155 枚で約 150 MB。

[記録処理](../runtime/details.py)は専用の 1 スレッドで順に書き、AI・ツール・ほかの会話を待たせない。次の場合は書けなかった分の件数だけを数える。

- 保存先の空きが 5 GiB 未満。書き込み時に約 10 秒間隔で調べ、空きが戻れば再開する。
- 既に書き込み待ちがあり、次の分を含めた見積もりが 約 6,700 万字相当（`64 << 20`）を超える。
- 書き込みに失敗した。

終了時は残りを最大 5 秒待つ。時間内に書き終えられなかった分は件数も残らない。

### ユーザーの名前と画像の取得

[user](../runtime/user.py) は、[常駐用に登録した GitHub の認証](../sagisysctl/readme.md#github)があれば、ランタイムの起動・再起動のたびに裏で 1 回だけ、持ち主の数値 ID・login・プロフィール画像を取得する。`reload` や画面の読み込みでは通信しない。

- 送り先は `api.github.com`（トークンを付ける）と `avatars.githubusercontent.com`（付けない）。転送には従わない。応答がなければ 15 秒で諦め、起動も会話も待たせない。
- 使うのは `secrets/gh/` のトークンだけ。直接起動でも、端末や OS に保存された別の認証は使わない。未登録なら問い合わせない。
- `runtime/user/github.json` に ID・login・画像を 1 組で保存し、所有者だけが読める権限（`0600`）にする。トークンは保存しない。画像は PNG・JPEG・GIF で 1 MiB まで。
- 失敗しても、登録のときに確かめた ID（`secrets/gh/gitconfig`）と保存した ID が同じなら、前の名前と画像を使う。違えば使わない。登録を別のアカウントに替えると、再起動の前でもすぐに出なくなる。失敗の理由は記録しない。

### 接続用の一時ディレクトリ

接続や照会が終わると失敗・時間切れでも中身ごと削除する。会話の作業場所や再開用の記録とは別。

- `runtime/a-*/` は Antigravity の一時作業場所と既定モデルの確認用の保存先。Windows ではここに空のホームも作る。シェルを許可した場合は MCP 中継の設定とソケットも置く。
- `runtime/codex-*/` は保存先未指定の接続とモデル・利用枠照会用の一時 `CODEX_HOME`。通常の認証ファイルへのリンクを含む。

### CLI が管理する外部のパス

[ログイン情報](#ai-の-cli-の保存先)のほかに、Linux の Antigravity はモデル一覧・利用枠照会のログと更新した認証を普段の `~/.gemini/antigravity-cli/` に残す。利用者の設定ファイルが新たにできる場合もある。鷺沢システムの会話はここには残さない。Windows ではこの場所には何も残さず、更新した認証は資格情報マネージャーに保存する。
