# 画面の Web サーバー

[鷺沢システムの画面](../../docs/system-chat.md)を配信し、画面からの操作を[ローカル API](../../docs/api.md) に中継する。ランタイムとは別のプロセスで動く。ランタイムの停止中も画面は開け、このホストの会話を読もうとすると `503` と理由が返る。ランタイムが動き出せば、そのまま使える。

| ファイル | 内容 |
|---|---|
| [server.py](server.py) | 起動、振り分け、画面のファイルの配信 |
| [gateway.py](gateway.py) | ランタイムへの中継と、許可する操作の一覧（`ROUTES`） |
| [nginx.py](nginx.py) | Linux の入口。systemd から受け取るソケットと、nginx が確かめたユーザーの照合 |
| [loopback.py](loopback.py) | localhost の入口。ループバックの待ち受けと、`Host`・`Origin` の検査 |
| [state.py](state.py) | Windows と macOS で動いている Web サーバーの様子（`data/service/web.json`）の読み取り |
| [test_web.py](test_web.py) | 安全の層の試験。直下で `python -m unittest runtime.web.test_web` |

## 起動の引数

Windows と macOS では、[`sagisysctl web start`](../../sagisysctl/readme.md#画面) で画面をビルドし、Web サーバーを起動する。次の引数は、直接動かすときと systemd のためのもの。

環境の `env/venv/` の Python で `runtime/web/server.py` を動かす。扱う環境は、このコードの場所で決まる。

| 引数 | 内容 |
|---|---|
| `--dist <フォルダ>` | 画面の成果物の場所。必須。フォルダがなくても API は動く |
| `--base <パス>` | 配置先のベースパス。`/` で始めて `/` で終える。既定は `/`、ポータルでは `/system/` |
| `--systemd` | systemd から受け取ったソケットで待つ（Linux）。省くと localhost で待つ |

localhost のポートは [`config/system.toml`](../../examples/system.toml) の `[web]` の `port`（既定 3110、1024〜65535）。変更は Web サーバーの再起動（`sagisysctl web restart`）で反映する。誤りがあれば Web サーバーだけが理由を出して終わり、ランタイムは動き続ける。

終了は SIGTERM か Ctrl+C。処理中の要求を待ってから終わる（別のホストを待つ要求があれば、最長 1 分ほど）。起動できなければ終了コードは 1。標準エラーには、書き込みと失敗だけを、登録済みの経路と状態コードで記録する。本文・ホストの名前・未登録の経路の文字列は残さない。

## 経路

ベースパスの後の部分。

| 経路 | 内容 |
|---|---|
| 空・`index.html`・`elements.js`・`partner.js`・`stream.js` | 画面の入口。毎回再検証する |
| `assets/<名前>` | ハッシュ付きの名前のファイル。1 年保存する |
| `GET api/health` | `{"ok": true}`。見回り用で、本人確認も `Host` の検査もしない |
| `GET api/peers` | このホストの名前と、直接つないだホストの一覧 |
| `api/v1/…` | このホストのランタイム。`…` はランタイムの `/api/v1/` より後と同じ |
| `api/peers/<名前>/v1/…` | 別のホストのランタイム |

- [映像と音声の配信](../../docs/api.md#映像と音声の配信)では `GET streaming`、`POST streaming/connect`、`POST streaming/destroy` を中継する。
- **ランタイムへの中継は `ROUTES` にある操作に限る。** `pc/…` は [管理の経路](../pc/operations.py)の `READS` と `WRITES` から生成し、それ以外は個別に登録する。未登録の経路は `404`。項目の過不足や形式の誤りは `400`。クエリの `host` は断る。
- 書き込みには、操作先の `GET overview` か `GET status` で得た `instance` を `X-Sagisawa-Instance` に付ける。本文は 256 KiB までの JSON。
- 別のホストに送る前の切断は、書き込みなら `424`（未送信）、読み取りなら `503`。送った後の切断と、応答がないときは `504`。同時に待つのは 12 件までで、超えたらすぐ `424` か `503` を返す。
- 1 KiB 以上の `GET` の応答は、ブラウザが受け取れるなら gzip にする。添付の中身は圧縮しない。

[「PC操作」](../../docs/system-chat.md#pc操作を開く)は `api/v1/pc/…`、直接つながるホストには `api/peers/<名前>/v1/pc/…` を使う。ユーザーの操作として中継し、会話向けの `/chrome/…` や `/computer-use/…` とは経路を分ける。確認への回答は操作先の `pc/asks/{id}/answer` に送る。依頼元の許可待ちを取り消しても、会話への通知が止まるだけで、操作先への回答にはならない。

### 成果物のフォルダ

要求のたびに `--dist` のフォルダを開く。フォルダ自身はリンク（Windows ではジャンクション）でもよく、付け替えれば次の要求から新しい版になる。その下のリンクはたどらない。`assets/` は 1 階層だけで、前の版のファイルも、作る側が同じフォルダに残す。

localhost の画面の CSP は、同じ場所のファイルだけを読み込ませる。Shadow DOM の `<style>` と `blob:` の画像（Mermaid の図と添付）は使える。インラインの `<script>`・`eval`・外部の読み込みは使えない。

## だれが使えるか

どちらの入口でも、別のホストを操作できるかは[ランタイムが接続元を調べて](../../docs/peers.md#ユーザーの操作)決める。

### localhost（Windows・macOS）

`127.0.0.1` と `[::1]` だけで待ち、**認証はしない。同じ PC で動くプログラムなら、だれでもユーザーとして操作できる。** 会話のコマンドも、ほかの OS ユーザーも含む。

ほかのサイトのページからは使えない。`Host` が `localhost`・`127.0.0.1`・`[::1]` と実際のポートの組でない要求（DNS リバインディング）と、`Origin` が違う要求、`Origin` のない書き込みを `403` で断る。

### nginx 経由（Linux）

`api/health` を除き、画面のファイルも含めて、次のどれか 1 つでも満たさなければ `403`。

1. ソケットにつないだプロセスの OS ユーザーが `www-data`。
2. nginx が渡すユーザーのメール（`X-Sagisawa-Email`）が、設定のメール（`X-Sagisawa-Expected-Email`、URL エンコード済み）と一致する。空と重複は断る。**同じ名前のヘッダーをブラウザから受け取らないように、nginx で必ず上書きする。**
3. 見る役のクッキー（`sagisawa_view` が `friend` か `public`）がない。
4. 書き込みは、同じオリジンから送られている。

nginx は、ベースパスを含むパスをそのまま渡す（`proxy_pass` に URI を付けない）。

systemd では次の条件で動かす。

- **`/system.slice` の直下のシステムの unit で、全プロセスをランタイムと同じ OS ユーザーで動かす。** ほかの形では、別のホストへのユーザーの操作が `403` になる（[Linux での本人確認](../../docs/peers.md#linux-での本人確認)）。root で動く `ExecStartPre=+…` などを同じサービスに置かない。
- `.socket` の unit から待ち受けを 1 本だけ渡す。`SocketUser=root`・`SocketGroup=www-data`・`SocketMode=0660`。`Accept=yes` は使えない。
- 書き込む場所はない。`ProtectSystem=strict`・`ProtectHome=read-only`・`PrivateTmp=yes`・`PrivateDevices=yes`・`NoNewPrivileges=yes`・`RestrictAddressFamilies=AF_UNIX` で動く。`ProtectHome` を `yes` にすると、コードとランタイムのソケットに届かない。
- メモリは待機中に約 30 MB。上限は 256 MB でよい。
- 要求がなくても終わらず、動き続ける。コードを更新したら再起動する。
