# sagisysctl で常駐を管理する

[本体を用意](../docs/operations.md#セットアップ)し、ランタイムを動かすユーザーの端末から通常権限で操作する。管理コマンドには Python 3.14 を使う。`code/` 直下での呼び出し方は次のとおり。

| OS | 状態の確認 |
|---|---|
| Linux・macOS | `sagisysctl/sagisysctl status` |
| Windows（cmd） | `sagisysctl\sagisysctl.cmd status` |

以下では表のコマンド名を `sagisysctl` と略す。複数の環境がある場合は、対象のコマンドを絶対パスで指定する。どこで実行しても、コマンドの実体がある環境を操作する。

## 登録と起動

[初回の手順](../docs/operations.md#セットアップ)に沿ってユーザーが `sagisysctl install` を実行する。直接起動していれば先に[停止する](../docs/operations.md#端末から直接動かす)。`code/.claude/worktrees/` 内の作業コピーや `env/` がリンクの環境では実行できない。

1. 不足している[フォルダと設定ファイル](../docs/operations.md#設定)を作り、権限と設定を確かめる。`projects.toml` は作らない。
2. `env/` に uv、gh、jq、rg、[画面](../webui/readme.md)のビルドに使う Node.js・npm、Windows では PowerShell 7 も入れる。Python 3.14 の仮想環境に端末のチャット用のパッケージを入れる。取得先は GitHub・nodejs.org・PyPI。[`computer_use build`](../docs/computer_use.md#導入と設定) で一度でも組み立てたホストでは、Microsoft が配布する .NET SDK と操作プログラムも更新する。操作プログラムを組み立てる際に、NuGet から Microsoft の部品と Concentus を取得する。[配信の部品](../docs/computer_use.md#配信の部品)は GitHub から取得し、そろわなくても、ほかの更新は続ける。常駐・管理コマンド・会話では専用の道具を PATH で優先し、[PowerShell](../docs/architecture.md#powershell-と終了コード) と Node.js は絶対パスで呼ぶ。ユーザーの PATH や道具は変えない。
3. [AI 用の GitHub 設定](#github)を整え、仮想環境の Python で常駐するよう登録する。初回と起動失敗後は起動を試みる。稼働中なら再起動せず、`stop` で止めてあれば停止したままにする。

再実行すると中身も照合し、不足・破損・版の違いがあるものだけを入れ直す。変更がなければ「登録は最新です。何も変えていません」と表示する。

| 稼働中に更新するもの | 反映方法 |
|---|---|
| 道具の版 | 次に会話から実行するコマンドで使う。使わなくなった版は次の常駐起動時に消える |
| 既存の仮想環境 | ほかの更新を済ませ、仮想環境の入れ替えだけを保留して終了コード `1` を返す。表示された順に、止めてから `install` を実行し、起動し直す。[画面](#画面)が動いているときも保留する |
| 常駐の定義 | 登録後に `stop` → `start` で反映する |

### 設定の事前確認

`install` と `github token` は、設定ファイルを読み込めない場合や、プロジェクトの登録・実行上限・`[link]` に誤りがある場合に処理を中止する。`install` は実行環境・常駐・Git の設定を変更せず、`github token` は入力を求めずにトークンをそのまま残す。表示された原因を直してから同じコマンドを実行する。

どちらも閲覧範囲は検査しない。**`[files_policy]` の `exclude` に指定した場所が 1 件でも存在しないと、`install` が成功しても、そのホストのファイル閲覧はすべて止まる。**

設置や設定変更の後は、そのホストの会話から [`runtime_api /files/roots`](../docs/files.md#設定の確認) を実行する。まず全体の `failure`、次に `items` 内の各登録の `failure` がすべて `null` であることを確かめる。

### 登録や起動に失敗したとき

`install` が終了コード `1` で終わったら、表示された原因を直し、登録が済んだかどうかで次の操作を選ぶ。

- **取得に失敗した場合やハッシュが一致しない場合**は、使用中の版・常駐の登録・認証はそのまま。接続や配布物を確認して `sagisysctl install` をやり直す。
- **登録できなかった場合**は、原因を直してから `sagisysctl install` を再実行する。`install` は `[link]` の誤りでも中止する。[ランタイムの直接起動](../docs/operations.md#設定に誤りがあるとき)では、`[link]` だけの誤りならホスト間の通信を止めて起動する。
- **登録後に起動できなかった場合**は `sagisysctl log` でログを確認し、原因を直してから `sagisysctl start` を実行する。

登録名は `sagisawa-system-` に環境のルートの絶対パスから決まる 8 桁を付けたもの。場所を変えるときは[移す前に登録を解除する](../docs/operations.md#保存先を移す)。

Linux・macOS では、起動時に `/opt/homebrew/bin`、`/usr/local/bin`、`~/.local/bin` を PATH の末尾に加える。`install` はこの PATH と LANG を `data/service/state.json` に記録する。変更したら `install` を再実行し、PATH・LANG は `restart`、Python や常駐の定義は `stop`、`start` の順で反映する。

### Linux

systemd のユーザーサービスを使う。必要な道具を PATH から呼べる端末で登録する。`~/.config/systemd/user/<登録名>.service` がログイン時に起動し、異常終了時は 10 秒後に起動し直す。常駐には HOME と登録時の PATH・LANG を渡す。Python が起動する前の失敗は `journalctl --user -u <登録名>` で調べる。

### macOS

画面からログインし、普段のターミナルで sudo を付けずに登録する。launchd が `~/Library/LaunchAgents/<登録名>.plist` を使い、ログイン時と異常終了時に起動する。登録時の PATH・LANG を使う。起動しなければシステム設定の「ログイン項目と機能拡張」も見る。

### Windows

Windows 10 1803 以降の NTFS で、ユーザーが通常の cmd を使う。新設時は先に専用フォルダの権限をランタイムの OS ユーザー・SYSTEM・Administrators だけに絞る。**共有フォルダやドライブ全体には適用しない。**

`C:\AI` を新しく作る例を示す。

```bat
mkdir C:\AI
icacls C:\AI /inheritance:r /grant:r "%USERDOMAIN%\%USERNAME%:(OI)(CI)F" "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F"
icacls C:\AI
```

この中に環境を置く。Codex を使う場合は開発者モードを有効にする。`install` は通常権限のログオンタスクを登録する。環境変数は起動時にレジストリから読む。

## 日常の操作

引数なしで概要、`sagisysctl help` で使い方を表示する。各操作には `--help` を付けられる。概要の版はディスク上の本体と設定のコミットを示す。次の表では先頭の `sagisysctl` を省く。

| 操作 | 用途 |
|---|---|
| `status [--details]` | 常駐とランタイムの状態を確認する。詳細には依頼本文やコマンドも出る |
| `log [行数]` | `data/service/logs/service.log` の末尾を読む（既定は 40 行） |
| `start` | 常駐を起動し、最長約 2 分間応答を待つ。すでに稼働中なら何もしない |
| `stop` | 実行中のコマンドがなければ停止する。中断してよい場合だけ `stop --force` を使う |
| `reload`・`restart` | [設定やコードを読み直す、または再起動を予約する](../docs/operations.md#ランタイムの更新) |
| `install` | [登録と起動](#登録と起動)を行う。更新後は表示に従って再起動、または停止してから起動する |
| `uninstall` | 実行中のコマンドがなければ停止し、登録を解除する。[画面](#画面)も止めて登録を消す。コード・設定・実行環境・データ・認証情報は残る |
| [`chrome`](../docs/chrome.md) | macOS と Windows で接続プログラムの登録・解除、拡張の画面のビルド、Chrome の接続診断を行う |
| [`chrome build`](../docs/chrome.md#更新する) | 拡張の画面だけをビルドする。会話からも実行できる。接続プログラムの登録は変えない。反映するには、ユーザーが Chrome で拡張を再読み込みする |
| [`computer_use build`](../docs/computer_use.md#導入と設定) | Windows で操作プログラムを組み立てる。会話からも実行できる。常駐の登録は変えず、次にランタイムを再起動したときに反映する |
| [`web`](#画面) | macOS と Windows で localhost の画面を起動・停止・更新し、状態と URL を表示する |
| [`cui`](../runtime/cui/readme.md) | 端末で表の統括と話す |
| [`link`](../docs/peers.md#link-のコマンド) | 接続の確認、停止・再開、鍵の登録・交換を行う |

### 実行環境の確認と修復

引数なしと `status` の「実行環境」には、必要な版があれば「そろっています」、不足や版の違いがあれば「sagisysctl install が必要です（理由）」と出る。後者の終了コードは `1`。中身までは調べないので、破損が疑われる場合は表示にかかわらず [`sagisysctl install`](#登録と起動) を実行する。

`install` はユーザーの Python 3.14 で動く。仮想環境の Python が見つからないときも、概要・`status`・`stop`・`uninstall`・`help` はユーザーの Python で使える。ほかの操作は `install` を案内し、終了コード `1` で止まる。起動や再起動では道具を取得しない。

### 実行する場所と停止後の動作

- `install`・`uninstall`・`start`・`stop`・`web start`・`web stop`・`github token`・`chrome install`・`chrome uninstall` はその環境の会話からは実行できない。`cui` には対話端末が必要。
- 会話から `restart`・`reload` を実行できるのは統括だけ。`sagisysctl restart` は会話からなら予約してすぐに戻り、会話の外からなら起動し直すまで最長 180 秒待つ。時間切れでも予約は残る。`status` で状態を確かめる。
- 停止後は `start` で再開する。Linux・macOS では次のログイン時（Linux で linger が有効なら OS の起動時）にも起動する。Windows では次のログオンでも停止したままになる。
- `uninstall` は実行中のコマンドがあると登録を残して終了する。中断してよい場合は先に `stop --force` を実行する。直接起動したランタイムは[端末から止める](../docs/operations.md#端末から直接動かす)。

### 画面

macOS と Windows では、ユーザーが端末で `sagisysctl web start` を実行し、表示された URL（既定は `http://localhost:3110/`）をブラウザで開く。[画面の使い方](../docs/system-chat.md)と[利用できる人の範囲](../runtime/web/readme.md#だれが使えるか)を確認する。

Web サーバーはランタイムとは別に動く。ランタイムの起動・停止・再起動は画面の配信に影響しない。ポートの変更は [Web サーバーの設定](../runtime/web/readme.md#起動の引数)を参照。Linux では systemd で管理するため、`web` は使えない。

| 操作 | 動作 |
|---|---|
| `web` | 状態と URL を表示する |
| `web start` | 今のソースからビルドして起動する。すでに動いていれば、ビルドし直して再起動する。PC を再起動した後も、ログインすると同じ処理で起動する |
| `web stop` | 止める。PC を再起動しても起動しない |
| `web restart` | 今のソースからビルドして再起動する。自動起動の登録がなければ何もせず、終了コード `1` を返す |

- `web start` は macOS では launchd に `<登録名>-web` を、Windows では同名のログオンタスクを登録する。起動に失敗しても登録が残っていれば `web restart` でやり直せる。`web stop` で登録を解除する。
- `web start` と `web stop` はユーザーの端末だけで使える。localhost の画面は認証なしでユーザーの操作ができるため、開くかどうかはユーザーが決める。`web restart` は、ユーザーが起動した画面の更新だけなので、会話からも実行できる。
- ビルドに失敗したら前回の成果物で動かし、理由を表示して終了コード `1` を返す。前回の成果物もなければ起動しない。直してから `web restart` を実行する。Node.js がなければ、先に `install` を実行する。
- ビルドの間は画面につながらないか、応答を待つ。最初の 1 回は、使うパッケージを npm から取得する。
- 記録は `data/service/logs/web.log`。起動に失敗した理由は `web` でも読める。

### 終了コード

| 値 | 意味 |
|---|---|
| `0` | 成功。登録がないときの `uninstall`、記録がないときの `log` も含む |
| `1` | 操作の失敗・拒否、診断で問題を検出、起動や再起動の確認が時間切れ |
| `2` | 引数の誤り。`github` の後に操作を指定しなかった場合も含む |
| `130` | Ctrl+C で操作を中断 |

引数なしと `status` では、常駐の未登録や登録内容の不一致、意図しない停止、設定の反映失敗、統括の AI が使えない場合、トークンの期限切れなどで `1` を返す。概要とログではホームのパスやトークン形式の文字列を伏せるが、ホスト名やほかのパスは表示される。

## GitHub

`install` の後に、ユーザーが [作業コピーへの影響](#作業コピーの認証を更新する)を確認し、AI 専用のコピーで登録する。対象のリポジトリと権限は GitHub で管理する。

1. ユーザーの端末で `sagisysctl github token` を実行する。[設定の事前確認](#設定の事前確認)が通って入力欄が出たら fine-grained トークンを貼る。**値は引数や会話に書かない。** トークンの有効性を GitHub に問い合わせ、持ち主を確認できたら登録する。対象リポジトリと権限は検査しない。GitHub の応答に期限がなければ「期限なし」と表示する。
2. 稼働中に初めて登録した場合は `sagisysctl restart` で反映する。トークンの値を替えただけなら再起動は不要。別のアカウントに替えた場合も認証はすぐに替わるが、[画面の名前と画像](../docs/system-chat.md#ユーザーの名前とアイコン)は次の再起動で替わる。
3. `sagisysctl github auth` で、作業コピーの内外の Git と gh が使う認証を、登録したトークンと手元で照合する。GitHub への問い合わせは行わない。会話からも確認できる。失敗したら GitHub の操作を止め、設定を確認する。

コミットの作成者名は登録時に `[link]` の `name`（省略時は OS のホスト名）から決まる。`sagisawa` なら `sagisawa (claude)`、ほかは `sagisawa-<名前> (claude)` になる。名前を変えたら `github token` で登録し直す。

登録後は、ランタイムが起動・再起動のたびに 1 回、[持ち主の login とプロフィール画像](../docs/architecture.md#ユーザーの名前と画像の取得)を GitHub から取得し、Web 画面でユーザーの名前とアイコンに使う。

常駐と会話は常に `GH_CONFIG_DIR` に `secrets/gh/`、`GIT_CONFIG_GLOBAL` にその中の `gitconfig` を使う。`hosts.yml` か `gitconfig` を読めなければ起動を中止する。[直接起動](../docs/operations.md#端末から直接動かす)では端末の認証を引き継ぐ。

**未登録でも常駐はユーザーの GitHub 認証を使わない。** `install` が無効な仮の値を設定し、作業コピーの認証設定は変えない。`status` の「未登録」だけでは終了コードは変わらない。

| 未登録の会話での操作 | 結果 |
|---|---|
| `gh` で GitHub に問い合わせる | 公開リポジトリでも HTTP 401 |
| HTTPS の Git | 公開リポジトリの clone・fetch は可能。非公開の読み取りと push は認証に失敗する。`git@github.com:` も HTTPS で接続する |
| 手元の commit | 可能。メールアドレスは `unregistered@localhost` |

漏えいのおそれがある場合は、先に GitHub で失効させる。交換するときも各環境で上の手順を使う。

### 作業コピーの認証を更新する

環境を移したとき、Git 管理のプロジェクトを追加したとき、`gh` の場所が変わったときは、ユーザーが `sagisysctl install` を実行し、`sagisysctl github auth` で確認する。認証先の更新だけならトークンの再入力も再起動も要らない。

- 登録済みなら `install` はトークンを変えず、`env/` の `gh` と認証フォルダを絶対パスで記録する。
- `github token` と登録後の `install` は `secrets/gh/gitconfig` と各作業コピーの `.git/config` の `credential.helper` を AI 用にそろえる。対象は本体、設定、`projects.toml` の `[projects]` と `[subprojects]` のうち Git で管理しているもの。変更した対象の名前は `install` の結果に出る。
- 同じ PC の複数の環境に同じ作業コピーを登録すると、後から `install` した環境のトークンに切り替わるため、環境ごとに作業コピーを分ける。
- **作業コピーの `credential.helper` はすべて置き換わる。** 登録を外しても設定は残る。ユーザーがそのコピーや worktree から HTTPS で GitHub に接続するときも AI 用のトークンを使う。GitHub 以外への HTTPS 接続では保存済みの認証が使えなくなる。

## Git での更新

統括が更新先を確認し、ユーザーが外部端末から本体と設定の通常コピーを一緒に進める。設定が Git 管理外の場合はそのまま使い、以下の Git 操作と版の確認は本体だけで行う。**更新に失敗しても自動では戻らない。**

### 更新前に確認する

1. [変更ごとの反映方法](../docs/operations.md#ランタイムの更新)と[再起動で止まるコマンド](../docs/operations.md#再起動で止めるコマンド)を確認する。`GET /jobs` と作業中の会話を見て、配信など中断できない処理が終わるまで待つ。`GET /status` の `instance` を控える。
2. `[link]` を使う場合は、両側で[共有鍵で許す操作](../docs/peers.md#権限)を確認する。
3. 両方のコピーで `git branch --show-current` が `main`、`git status --porcelain` が空（未追跡もなし）と確かめる。
4. 両方で `git fetch origin main` を実行し、`git rev-parse HEAD FETCH_HEAD` で変更前と更新先の SHA をそれぞれ控える。両方で `git merge-base --is-ancestor HEAD FETCH_HEAD` が成功するまで進めない。

### 反映して確かめる

1. ユーザーが `sagisysctl stop` を実行する。実行中のコマンドが原因で停止を断られたら、その終了を待って `sagisysctl stop` を再実行する。「止まっています」と表示されてから次に進む。
2. 両方で `git merge --ff-only <そのコピーの更新先SHA>` を実行する。途中で失敗したら両方の版を確認し、組がそろうまで起動しない。
3. `sagisysctl install` が成功したら `sagisysctl start` で起動し、`sagisysctl status` で実行環境と稼働状態を確かめる。
4. 両方の HEAD が更新先と一致し、`GET /status` の `instance` が変わったことを確認する。`config.failure` と `GET /peers` の `failure` がともに `null` で、相手と接続できていることを確かめる。

### 起動しないときに戻す

1. ユーザーが外部端末から該当 OS の手順で常駐を停止する。両方に作業中の変更がないことを確認する。
2. 各コピーで `git switch --detach <控えた変更前のSHA>` を実行する。
3. `sagisysctl install` で登録を確かめ、停止中なら `sagisysctl start` を実行する。更新時と同様に版と稼働状態を確かめ、[残っている作業を確認](../docs/operations.md#残っている作業の確認)する。
4. 修正後は再び停止し、両方で `git switch main` してから更新する。停止中は稼働確認や再読込・再起動の操作を省き、版をそろえてから手順 3 と同じ方法で起動する。登録一覧や上限を変えた場合は起動後に読み直しを確認する。

## 接続準備

本体直下で、目的の列のコマンドだけを使う。

| OS | 動作確認 | 共有鍵の受け取り | 統括への試しの依頼 |
|---|---|---|---|
| Linux | `python3.14 sagisysctl/setup/check.py` | `python3.14 sagisysctl/setup/receive.py 相手名 SSH接続名` | `python3.14 sagisysctl/setup/trial.py 依頼文ファイル` |
| macOS | `python3.14 sagisysctl/setup/check.py` | `python3.14 sagisysctl/setup/receive.py 相手名 SSH接続名` | `python3.14 sagisysctl/setup/trial.py 依頼文ファイル` |
| Windows | `py -V:3.14 sagisysctl\setup\check.py` | `py -V:3.14 sagisysctl\setup\receive.py 相手名 SSH接続名` | `py -V:3.14 sagisysctl\setup\trial.py 依頼文ファイル` |

- `check.py` は一時環境にネットワーク経由で道具と仮想環境を用意し、模擬 AI で検査する。項目名の一部を引数に指定すると、一致した項目だけを実行し、手元に同じ版の実行環境があれば使う。macOS では launchd の一時ジョブでも確認する。**`--ai` を付けると実際の AI の利用枠を使う。**
- `receive.py` は[共有鍵の登録](../docs/peers.md#相手を登録する手順)でユーザーが自分の端末から使う。SSH で相手のホームの `sagisawa-link-handoff/自分のホスト名.key` を受け取り、登録成功後に受け渡し用の鍵を消す。接続確認は最長 3 分。
- `trial.py` は稼働中の統括に UTF-8 の依頼文を**実際に送る**。新しいタスクのワーカー・レビュワー・PR・報告・完了を最長 45 分確認する。Ctrl+C で表示を終了しても作業は続く。再実行で続きを見られる。`--new` を付けると新たに依頼する。

### Antigravity の更新

会話を終えてからユーザーが普段の端末で `agy update` と `agy --version` を実行する。[Windows の制約](../docs/architecture.md#windows-での-antigravity)を確認し、必要に応じて `py -V:3.14 sagisysctl\setup\check.py --ai` で動作を確認する。
