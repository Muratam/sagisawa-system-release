<img src="docs/icon.png" width="16%" alt=""> <img src="docs/logo.svg" width="55.5%" alt="Sagisawa System">

# 概要

鷺沢システムは、[Claude Code・Codex・Antigravity](docs/architecture.md#ai-の-cli-への接続)を活用し、複数のAIで協働するセルフホスト型のAI実行基盤です。

<img src="docs/webui_example.png" width="100%" alt="Web UI の画面。左に統括の AI との会話、右に AI の利用状況と、統括・タスクの一覧が並ぶ">

- **日常のAIのロール** — 相談・調査を行う使い捨ての [チャット](roles/chat.md)、[設定した人格](docs/operations.md#パートナー)で会話できる永続の [パートナー](roles/partner.md)
- **開発のAIのロール** — 進行状況を一元管理してタスクをワーカーに割り振る[統括](roles/supervisor.md)、実装と動作確認を行う[ワーカー](roles/worker.md) と [レビュワー](roles/reviewer.md)
- **`sagisysctl` での一元管理** - 専用の管理CLI [`sagisysctl`](sagisysctl/readme.md) での、実行環境の構築・常駐管理・[GitHub認証](sagisysctl/readme.md#github)・[Web UI](sagisysctl/readme.md#画面)や[Chrome拡張](runtime/prompts/chrome.md#初めて接続する)のセットアップ
- **ランタイムでの状態の一元管理** — [依存関係](docs/api.md#開始条件と作業場所の準備)に応じた並列実行、会話・タスクの[保存](docs/architecture.md#sqlite-に保存する記録)と[復旧](docs/operations.md#異常終了後の復旧)
- **ランタイムの操作の共通インターフェイス** — [Web UI](docs/system-chat.md)・[CUI](runtime/cui/readme.md)・[ローカル API](docs/api.md)・[AIが使える `runtime_api`](mcps/shell/readme.md)
- **別ホスト間での連携** — [Linux・Windows・macOS](docs/peers.md)で、各ホストで起動した鷺沢システムを相互に接続・連携
- **AIによる PC 操作** — [Chrome](runtime/prompts/chrome.md) や [Windows アプリ](runtime/prompts/computer_use.md)をAIが操作
- **拡張性** — [パートナーのロールのカスタマイズ](docs/api.md#起動時の指示文)、[外付けコマンド](docs/operations.md#外付けコマンド)でのカスタムツール・カスタムサービス連携


以下の手順で実行環境を構築して鷺沢システムを利用できます。 

```sh
SETUP_PATH=~
git clone https://github.com/Muratam/sagisawa-system-release.git "$SETUP_PATH/sagisawa-system/code" && cd "$_/sagisysctl"
./sagisysctl install
./sagisysctl web start
```
実行後は `http://localhost:3110/` でAIと会話できるので、以降はAIに [セットアップ](docs/operations.md#セットアップ)を参照させてお好みで設定させてください。

# AI向けの開発規約

- 実装を読まずに知る必要があることはドキュメントに書く。特定の実装を変更するときだけ必要な理由や注意点は、該当コードのコメントに書く。コードから明らかなことは説明せず、同じ説明を重ねない。
- OS で違う処理は [runtime/platform/](docs/architecture.md#os-ごとの違い) にまとめる。
- Python の関数は引数（`self`・`cls` を除く）と戻り値に型を明記する。変数・属性に個別の型注釈は付けず、`dataclass` のフィールドなど実行に必要な型定義は残す。
- 直下で `mypy .` を実行し、[pyproject.toml](pyproject.toml) の strict 設定で検査する（[mypy の導入](docs/operations.md#mypy-の導入)）。
