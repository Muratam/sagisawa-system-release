<img src="docs/icon.png" width="16%" alt=""> <img src="docs/logo.svg" width="55.5%" alt="Sagisawa System">

# 概要

鷺沢システムは、日常の相談からソフトウェア開発まで、[Claude Code・Codex・Antigravity](docs/architecture.md#ai-の-cli-への接続) を使い分けられるセルフホスト型の AI 実行基盤です。

設計や仕様をチャットで相談し、その場で「この案で進めて」と頼むと、自動で複数の AI が分担して作業します。結果は相談したチャットに届きます。

<img src="docs/webui_example.png" width="100%">

- **相談・調査** — 話題ごとに開く[チャット](roles/chat.md)と、[人格を設定](docs/operations.md#パートナー)して会話を続けられる[パートナー](roles/partner.md)
- **開発の分担** — [統括](roles/supervisor.md)が依頼をタスクに分け、[ワーカー](roles/worker.md)が実装・動作確認を、[レビュワー](roles/reviewer.md)が PR のレビューを担当
- **並列実行と復旧** — タスクの[依存関係](docs/api.md#開始条件と作業場所の準備)に応じた並列実行と、会話・タスクの[保存](docs/architecture.md#sqlite-に保存する記録)・[復旧](docs/operations.md#異常終了後の復旧)
- **PC 間の連携** — [Linux・Windows・macOS](docs/peers.md) 間での会話・タスクの参照と、統括同士の作業依頼
- **AI による PC 操作と配信** — 許可した [Chrome のタブ](docs/chrome.md)や [Windows アプリ](docs/computer_use.md)の操作、[映像と音声の配信](docs/streaming.md)
- **操作方法** — [Web UI](docs/system-chat.md)・[CUI](runtime/cui/readme.md)・[ローカル API](docs/api.md)・[AI 用の `runtime_api`](runtime/prompts/readme.md)
- **拡張** — [パートナーの指示文](docs/api.md#起動時の指示文)の変更、[外付けコマンド](docs/operations.md#外付けコマンド)による独自ツールやサービスとの連携
- **環境の構築と管理** — [`sagisysctl`](sagisysctl/readme.md) での常駐管理、[GitHub 認証](sagisysctl/readme.md#github)・[Web UI](sagisysctl/readme.md#画面)・[Chrome 拡張](docs/chrome.md#初めて接続する)のセットアップ

以下の手順で実行環境を構築し、Web UI を起動します。

```sh
SETUP_PATH=~
git clone https://github.com/Muratam/sagisawa-system-release.git "$SETUP_PATH/sagisawa-system/code" && cd "$_/sagisysctl"
./sagisysctl install
./sagisysctl web start
```

`http://localhost:3110/` を開くと AI と会話できます。以降の設定は、AI に「[セットアップ](docs/operations.md#セットアップ)の手順に沿って進めて」と頼めます。

# AI向けの開発規約

- 実装を読まずに知る必要があることはドキュメントに書く。特定の実装を変更するときだけ必要な理由や注意点は、該当コードのコメントに書く。コードから明らかなことは説明せず、同じ説明を重ねない。
- OS で違う処理は [runtime/platform/](docs/architecture.md#os-ごとの違い) にまとめる。
- Python の関数は引数（`self`・`cls` を除く）と戻り値に型を明記する。変数・属性に個別の型注釈は付けず、`dataclass` のフィールドなど実行に必要な型定義は残す。
- 直下で `mypy .` を実行し、[pyproject.toml](pyproject.toml) の strict 設定で検査する（[mypy の導入](docs/operations.md#mypy-の導入)）。
