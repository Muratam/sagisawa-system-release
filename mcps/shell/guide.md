# コマンドを実行して出力を読む

`shell` の `command` にコマンド、`description` に目的を書く。たとえば会話の作業場所でファイルを探すには、次の引数を渡す。

```json
{"command":"rg --files","description":"作業場所のファイルを確認","cwd":".","background":false}
```

- `background: false` なら終了を待ち、ジョブ番号・出力・終了コードを返す。
- `background: true` ならすぐにジョブ番号だけを返す。`output` の `number` にその番号を渡して出力を読む。
- どちらも `more` が真なら、同じ番号と直前の `next_offset` を使い、`output(number, offset=next_offset)` で続きを読む。
