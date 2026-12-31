# シェル MCP

## 接続

ランタイム内で `runtime.run` の `ready` に渡す関数の例。あらかじめ `server, peer = socket.socketpair()` で接続を作り、相手側は `peer` を使う。

```python
from runtime.mcp import MCP

def ready(mcp: MCP) -> None:
    mcp.attach(server, allowed=frozenset({"shell", "output", "open_image"}))
```

- `attach` はランタイム側のストリームソケットを引き取る。接続ごとに `allowed` が必須。`frozenset({"output", "open_image"})` なら一覧にもこの 2 件だけが出る。要求で権限は変えられない。ジョブは全接続で共有する。
- `shell` の `cwd` と `open_image` の `path` が相対パスなら `attach` の `cwd` を基準にする。Claude・Codex・Antigravity は会話の作業場所（`Adaptor._attach` の既定値）、上の例のように `MCP.attach` で省略した場合はランタイムの作業場所。絶対パスも使える。
- Antigravity の [CLI 用一時ディレクトリ](../../docs/architecture.md#antigravity-の接続)は基準にしない。許可したツールだけを CLI の権限設定と中継の `enabledTools` に指定し、ランタイムでも毎回確認する。
- Codex は `shell`（`background=false`）の終了を待つ間も他のツールや追加指示を処理する。返答が先に終わってもコマンドは続き、後から届いた結果はその返答には渡さない。
- `record` を指定すると、ツール名と引数の検査後、実行前に `record(name, arguments, granted)` を呼ぶ。引数はコピー、許可は真、拒否は偽。複数スレッドから呼ぶ。HTTP 起動時の[権限](../../docs/architecture.md#ツールの権限)はランタイムが決める。`disconnected` を指定すると接続処理の終了時に一度呼ぶ。
- `identify` には、要求の `_meta` から CLI が付けた実行の番号を読む関数を渡す。CLI の通知と同じ実行の記録にまとめるために使う。
- UTF-8 の JSON-RPC 2.0 を 1 行に 1 件送る。`initialize` の応答（対応バージョン `2025-06-18`）を受けて `notifications/initialized` を id なしで送る。通知に応答はない。`ping` は初期化中も使える。
- 初期化後は `tools/list` と `tools/call` を使える。応答は完了順なので id で照合する。権限拒否は JSON-RPC エラー `-32000`、引数の誤りは `-32602` で、誤った引数の名前と指定できる引数を示し、値は載せない。

## ツール

- `shell(command, description, cwd, background)` は OS のシェル（Linux は Bash、Windows は PowerShell 7）で実行する。`background=true` ならすぐ番号を返す。`false` なら終了を待って番号と出力を返す。
  - 会話のコマンドの PATH には [`runtime_api`](#runtime_api) がある。[実行中の一覧と停止](../../docs/api.md#コマンドの履歴)にも使う。
  - Windows では、任意の引数 `stdin`（標準入力に UTF-8 で渡す文）が加わる。1 行でも複数行でも、同じスクリプトとして動く。[終了コードの決まりとほかの違い](../../docs/architecture.md#windows-での動き)。
- `output(number, offset=0)` は標準出力と標準エラーを最大 64 KiB 読む。続きは `next_offset`（バイト位置）から読む。
- `open_image(path)` は画像ファイルを開き、AI に見せる。
  - コマンドと同じ OS ユーザーで読む。通常のファイルだけを開き、リンクはたどる。
  - 形式は中身で判定する。PNG・JPEG・GIF・WebP の 3 MiB 以下、縦横とも 8000 px 以下に限り、超えるものは縮小せずに断る。AI がコマンドで縮小した控えを作って開く。
  - 結果は、パス・種類・幅・高さの JSON（`content[0]`）の後に、画像（`content[1]`）を置く。画像は[ツールの入出力の記録](../../docs/architecture.md#ツールの入出力の記録)と、AI の CLI の会話の記録に残る。

`shell` と `output` は UTF-8 の文字の途中で区切られた場合、その文字の先頭を `next_offset` にする。`more` が真ならすぐに続きを読める。実行中（`returncode` が null）で未確定のバイトだけが残るときは `more` が偽になるので、時間を置いて同じ位置から読む。終了時に途切れた末尾を含め、不正なバイト列は「�」に置換する。Windows では、UTF-8 でない行を OS の文字コードで読み、CRLF を LF にする。`next_offset` はどちらも元のバイト位置。

成功時の `content[0].text` は JSON。実行時のエラーは `isError` が真で本文はエラーの説明。メソッド・名前・引数の誤りは ValueError。

## runtime_api

`runtime_api [GET|POST|PUT] /パス` で[ローカル API](../../docs/api.md) を呼ぶ。`/api/v1` は書かない。クエリを含むパスは引用符で囲む。GET は省略でき、標準入力を読まない。

```sh
runtime_api /tasks
runtime_api '/tasks?completed=false' | jq '.[].short'
runtime_api '/tasks?host=desktop-pc'
```

出力が大きいと、CLI が一部を省いて AI に渡すことがある。`jq` で項目を絞るか、応答をファイルに保存して必要な箇所を読む。

POST・PUT の本文は標準入力に JSON で渡す。本文が不要なら `runtime_api POST /tasks/T1/start` のように呼べる。Bash の `while read` の中では残りの行を読ませないよう、本文のない POST・PUT に `</dev/null` を付ける。

```bash
runtime_api PUT /title <<< '{"title":"週末の旅行"}'
```

PowerShell では `shell` の `stdin` に JSON を指定するか、パイプで渡す。

```powershell
'{"title":"週末の旅行"}' | runtime_api PUT /title
```

成功時は応答の JSON だけを標準出力に出す。失敗時は標準出力を空にし、理由を標準エラーに出す。終了コードは成功なら 0、API の拒否なら 22、引数の誤りなら 2、その他の失敗も 0 以外。Bash でパイプの途中の失敗を終了コードに反映するには `set -o pipefail` を使う。

制限時間は Linux では curl の実行全体で 60 秒、Windows では通信が途絶えてから 60 秒。時間切れでコマンドが失敗しても書き込みは済んでいることがある。送り直す前に実際の状態を確かめる。

## 実装の交換

[implementation.py](implementation.py) を変更したら、対象の環境で `sagisysctl reload` を実行し、[シェル MCP の結果](../../docs/operations.md#ai-接続とシェル-mcp-の再読込)を確認する。

ランタイム内の `mcp.reload()` はシェル MCP だけを扱う。起動後に `mcps/shell/__init__.py`・`mcps/shell/picture.py`・`runtime/jobs.py`・`runtime/platform/` の Python ファイル（使うたびに読む `windows/worktree_commands.py` を除く）のどれかが変われば再起動が必要。

- 変更がなければ `False`。変更があれば別の名前空間に読み込み、同期関数 `call` が 3 引数を取れることを確認して `Shell.replace` で交換し、`True` を返す。既存の接続も次の呼び出しから切り替わり、実行中の処理・コマンドはそのまま続く。
- 読み込みや検査の失敗時は例外を送出し、元の関数を保つ。実行結果は検査しない。再起動時はディスク上のファイルを使うので、読み込みに失敗したら再起動前に修正し、再読込する。
