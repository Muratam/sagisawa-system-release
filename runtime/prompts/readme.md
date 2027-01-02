# runtime_api

会話の `shell` からランタイムの[ローカル API](../../docs/api.md) を呼ぶコマンド。実行ファイルは [runtime/platform/bin/](../platform/bin/) にあり、[会話のコマンドの PATH](../../docs/architecture.md#os-ごとの違い) に入る。

## 文書

AI に渡す文書は `<機能>/` にまとめる（[書き方](../../docs/architecture.md#ai-に渡す文書)）。この直下に置くファイルは開発者向けの readme.md だけ。

| 機能 | AI に渡す文書 | 開発文書 |
|---|---|---|
| ランタイムの操作、登録プロジェクトと外付けコマンドの一覧、PC の操作に共通の指示 | [常設指示](runtime_api/instructions.md) | [API](../../docs/api.md)・[別のホスト](../../docs/peers.md)・[ファイル](../../docs/files.md) |
| Chrome | [常設指示](chrome/instructions.md)・[操作ガイド](chrome/guide.md) | [Chrome](../../docs/chrome.md) |
| Windows アプリ | [常設指示](computer_use/instructions.md)・[操作ガイド](computer_use/guide.md) | [computer_use](../../docs/computer_use.md) |
| 映像と音声の配信 | [常設指示](streaming/instructions.md)・[操作ガイド](streaming/guide.md) | [配信](../../docs/streaming.md) |

## 使い方

`runtime_api [GET|POST|PUT] /パス` で[ローカル API](../../docs/api.md) を呼ぶ。`/api/v1` は書かない。クエリを含むパスは引用符で囲む。GET は省略でき、標準入力を読まない。

```sh
runtime_api /tasks
runtime_api '/tasks?completed=false' | jq '.items[].short'
runtime_api '/tasks?host=desktop-pc'
```

出力が大きいと、CLI が一部を省いて AI に渡すことがある。`jq` で項目を絞るか、応答をファイルに保存して必要な箇所を読む。

POST・PUT の本文は標準入力に JSON で渡す。本文が不要なら `runtime_api POST /tasks/T1/start` のように呼べる。Bash の `while read` の中では残りの行を読ませないよう、本文のない POST・PUT に `</dev/null` を付ける。

```bash
runtime_api PUT /self/title <<< '{"title":"週末の旅行"}'
```

PowerShell では `shell` の `stdin` に JSON を指定するか、パイプで渡す。

```powershell
'{"title":"週末の旅行"}' | runtime_api PUT /self/title
```

成功時は応答の JSON だけを標準出力に出す。失敗時は標準出力を空にし、理由を標準エラーに出す。終了コードは成功なら 0、API の拒否なら 22、引数の誤りなら 2、その他の失敗も 0 以外。

- 会話の Bash は `pipefail` が有効で、パイプの途中の失敗も終了コードに出る。`head` などが先に読み終わって 141 になったとき、必要な出力があれば再実行は不要。ただし `&&` の続きは実行されず、`set -e` ならそこで止まる。
- PowerShell で途中の失敗を検出するには、パイプのすぐ次の行に `if (-not $?) { exit 1 }` と書く。元の終了コードは残らない。

[ホスト間のコピー](../../docs/files.md#ホスト間のコピー)を除き、制限時間は Linux では curl の実行全体で 60 秒、Windows では通信が途絶えてから 60 秒。時間切れでコマンドが失敗しても書き込みは済んでいることがある。送り直す前に実際の状態を確かめる。
