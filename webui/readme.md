# 画面（webui）

[鷺沢システムの Web 画面](../docs/system-chat.md)と Chrome 拡張の画面。React・TypeScript・Vite・CSS Modules で書く。

| 場所 | 中身 |
|---|---|
| `shared/` | 両方の画面で使う意匠と部品。`styles/base.css` に色・余白・字・動きの変数、`components/` に部品、`icons/` にアイコン、`texts.ts` に部品が出す文言 |
| `core/` | 画面を持たない共通の処理（React に頼らない）。[通信と会話](#通信と会話core)を参照 |
| `system/` | 鷺沢システムの本体の画面 |
| `elements/` | `elements.js` で公開する Web Components。外に見せる型は `public.ts` |
| `stream/` | `stream.js` で公開する配信の視聴部品と `openStream`。型は `public.ts` |
| `partner/` | `partner.js` で公開する、画面を持たないパートナーの会話。外に見せる型は `public.ts` |
| `standalone/` | localhost の画面枠（`index.html`） |
| `chrome/` | Chrome 拡張の画面。拡張の本体（`manifest.json`・権限の判定・接続と停止）は [runtime/chrome/extension/](../runtime/chrome/extension/)。画面の文言も本体の `_locales/ja/messages.json` から取り込む |
| `build/` | 2 つのビルド（`vite.web.ts`・`vite.chrome.ts`）に共通の設定 |

## 開発する

このフォルダで、Node.js 26 の npm を使う。

```sh
npm ci
npm run dev            # Web 画面の開発サーバー
npm run check          # 型検査・lint・テスト・2 つのビルド。成果物は dist/web/ と ../runtime/chrome/extension/dist/
npm test               # core/ と system/ の判定のテスト（Node.js の node:test）
npm run build:types    # 公開する型。dist/types/ に出る
npm run build:web      # 片方だけなら build:web か build:chrome
```

リポジトリ直下の `python3.14 sagisysctl/setup/check.py 画面` は、専用の Node.js を入れた一時環境で同じ検査と、成果物の切り替えを確かめる。

開発サーバーは画面だけで、API にはつながらない。会話を出して動かすには、`npm run build:web` の `dist/web/` を [Web サーバー](../runtime/web/readme.md)の `--dist` に渡す。

依存は `npm install --save-exact --ignore-scripts <名前>@<版>` で加え、`package-lock.json` も一緒にコミットする。ビルドではパッケージのインストール時のスクリプトを実行しない。

## 公開する部品

`npm run build:types` が、3 つの `public.ts` から `dist/types/` に `.d.ts` を作る。使う側のリポジトリには、このフォルダを丸ごと写す。

### `<sagisawa-system>`

`elements.js` を読み込むと `<sagisawa-system>` が使える。1 ページに 1 つだけ置く。プロパティ・メソッド・イベントは [elements/public.ts](elements/public.ts)。

```js
await import("/system/elements.js"); // localhost では /elements.js
const system = document.querySelector("sagisawa-system");
system.addEventListener("navigate", ({ detail: { target, replace } }) => { /* target を URL にする */ });
system.openConversation({ host: "", conversation: null }); // 読み込んだときと popstate で、URL の場所を渡す
```

- 親要素に高さを指定する。部品はその幅に合わせて配置を変え、左右に余白を取る。
- ページを開いたときとブラウザで戻る・進む操作をしたときに、[URL のクエリ](core/place.ts)からホストと会話を読み、`openConversation()` に渡す。この呼び出しでは `navigate` は起きない。
- 画面内の移動は `navigate` で受け取り、ページ側で URL を更新する。`replace` が真なら今の履歴を置き換える。[localhost の実装例](standalone/main.tsx)も参照。
- 表示を隠すには、部品の定義後に `active` プロパティを `false` にする。隠れている間も `navigate` は届くので、別の画面を表示中なら移動先だけを覚えておく。
- `alertchange` は異常（`bad`）、ユーザーの対応待ち（`ask`）、どちらもない状態（`null`）を知らせる。
- 新しい異常かユーザーの対応待ちが、見ていない間に出たら、ページの題名に「● 」を付け、見たら外す。
- API の場所は、読み込んだ JS の場所から決まる。書きかけは sessionStorage、欄と PC 操作の設定のタブの選択は localStorage に、置いたページのオリジンごとに残す。

### `createPartner(id)`

パートナー 1 人の今の会話を追い、状態と操作だけを渡す。通信・下書き・復旧は鷺沢システムの画面と同じ `core/` が行い、React は要らない。

```ts
import type { PartnerModule } from "<写した場所>/partner/public";

const url: string = "/system/partner.js"; // 使う側のビルドで解決させず、実行時に読む
const { createPartner } = (await import(/* webpackIgnore: true */ /* turbopackIgnore: true */ url)) as PartnerModule;
const partner = createPartner("sagisawa");
const stop = partner.subscribe(() => draw(partner.state)); // useSyncExternalStore(partner.subscribe, () => partner.state) でもよい
```

- 同じ `id` のものは、1 ページに 1 つだけ作る。隠すときは `setActive(false)`、使い終えたら `dispose()`。
- 状態が変わったときだけ `state` が新しい値になる。エラーや接続状態は[種類](partner/public.ts)で返す。案内の文は表示する側で用意する。
- 入力欄には `draft` を表示する。編集できるのは `writable` が真のとき、送信できるのは `block` が `null` のとき。`conversation` が `failed` でも `writable` なら、送るともう一度つなぐ。
- 発言が断られると、文と添付は自動で入力欄に戻る。届いたか分からない発言は `outgoing` に残り、会話に出れば消える。自動で送り直さない。`restorable` があれば「入力欄に戻す」を表示し、押されたら `restore()` を呼ぶ。
- 下書きは会話が新しくなっても引き継ぐ。添付は引き継げないので外し、名前を `lostAttachments` に出す。どちらも `<sagisawa-system>` の入力欄とは別。
- 止まった会話の再開や、つながらない理由の確認は鷺沢システムの画面で行う。`conversation` が `stopped` か `failed` のときは、`state.target` を `openConversation()` に渡して会話を開くボタンを用意する。

### `<sagisawa-system-stream>` と `openStream`

[配信](../docs/streaming.md)を視聴する。ポータルでは `/system/stream.js`、localhost のルートで使うときは `/stream.js` をモジュールとして読む。型は [stream/public.ts](stream/public.ts) の `StreamModule` など。React は不要。

```html
<script type="module" src="/system/stream.js"></script>
<div style="width:100%;aspect-ratio:16/9">
  <sagisawa-system-stream name="sagisawa"></sagisawa-system-stream>
</div>
```

要素は親の幅と高さに広がる。親の高さが決まるようにする。複数置くと、それぞれが接続する。

| 属性と同名のプロパティ | 使い方 |
|---|---|
| `name`・`host` | 配信名と管理ホスト。`host` の省略・空文字・手元の名前は手元を指す |
| `volume`・`muted` | 音量は 0〜1（既定 1）。`muted` 属性は値が `"false"` でも消音。解除するには属性を外す |
| `fit` | `contain`（既定）は全体を収める。`cover` は枠いっぱいに映してはみ出す部分を切る。`fill` は枠に合わせて伸縮する |
| `active` | `active="false"` だけが視聴を止める。プロパティでは真偽値を使う |

- 一時的に音量を下げるには `gain`（0〜1、既定 1）を変える。`fade(0.2, 100)` は 100 ミリ秒で倍率を 0.2 にする。消音時以外の音量は `volume × gain`。途中で `volume` を変えてもフェードは続く。`sinkId` で出力先を選べない場合は元の出力先のまま。
- `status` または `soundBlocked` が変わると `statuschange` が起きる。要素に直接リスナーを付け、両プロパティを読む。音の自動再生が制限されると映像だけが出て `soundBlocked` が真になる。ページを 1 回押すかキーを打つと音が出る。
- `connecting` は初回の接続中、`playing` は再生中。映像を表示するのは `playing` と、最後の映像を残す `reconnecting` の間だけ。ほかの状態では透明になる。
- 合成ホストから終了の合図が届くと、その時点で切断と判断する。10 秒以上再生していた場合は切断を検知すると待たずに再接続を試す。短い接続や失敗が続く場合は 1 秒から倍々に最長 30 秒まで間隔を延ばす。`failed` は接続の拒否や失敗、`signed-out` は再ログインが必要な状態。`missing`（配信なし）の間は 5 秒ごとに試す。
- 再接続時に、「PC操作」で合成を止めた配信は `410` で `failed`、破棄した配信は `404` で `missing` になり、最後の映像が消える。終了の合図が届かないと、[映像が十数秒残ることがある](../docs/streaming.md#停止破棄後に映像が消えるまで)。同じ名前で作り直すと自動で接続する。
- H.264 を使えないブラウザでは、要素は理由を表示せずに再接続を繰り返す。配信側でエンコーダーがすべて使えなくなった場合は、すでに接続している画面に次の `PUT /streaming` まで最後の映像が残る。
- `name` が空、`active` が偽、または DOM から外れると `closed` になり、視聴だけが終わる。接続を保って移すには同じ処理の中で戻すか `moveBefore` を使う。

自分で再生する場合は、例えば `<video autoplay playsinline muted></video>` に次のように映す。

```js
const { openStream } = await import("/system/stream.js");
const connection = await openStream({ name: "sagisawa" });
document.querySelector("video").srcObject = connection.mediaStream;
const unsubscribe = connection.subscribe(() => console.log(connection.status));
function stopViewing() {
  unsubscribe();
  connection.close();
}
```

`openStream` は初回に接続できないと失敗し、`error.code` が `missing`・`signed-out`・`failed` のいずれかになる。一度つながれば自動で再接続し、同じ `mediaStream` のトラックだけを交換する。`host` と `signal` も渡せる。`signal` で中断すると接続前ならその理由で失敗し、接続後なら視聴を終える。

## 通信と会話（core）

| ファイル | 中身 |
|---|---|
| `api.ts` | 要求の組み立てと応答の型。`base.ts` の `BASE` が配置先のベースパス |
| `feed.ts` | ホストごとの今の状態（`/overview`）。同じページの画面とパートナーで取得結果を共有する。初回は全体を読み、以後は変わった会話とタスクを番号ごとに更新する |
| `session.ts` | 1 つのホストの会話の取得と操作。下書きの保存・添付の転送・送信結果の確認・再接続を含む。`partner` を渡すと、そのパートナーの今の会話だけを追う |
| `pc.ts` | 1 つのホストの PC操作（Chrome と Computer Use）の状態と操作。`/overview` の `instance` か `pc_revision` が変わると状態を読み直す。操作は自動で送り直さず、失敗と結果不明を区別する |
| `hub.ts` | 本体の画面の状態。ホストごとのセッションと PC操作をまとめ、画面の表示状態に合わせて更新間隔を変える |
| `model.ts` | 通信も画面も持たない判定 |

## PC操作

[「PC操作」](../docs/system-chat.md#pc操作を開く)の一覧と接続・停止は `system/Pc.tsx`、確認と Child Session の終了のダイアログは `PcDialog.tsx`、対象ごとの状態・許可と担当の設定は `PcSettings.tsx`、サイトの許可の一覧と一括編集は `PcSites.tsx` が受け持つ。一括編集の入力は拡張の `consent.js` の `siteNamed` で読み、`siteLists.ts` で現在の許可との差分を求める。「確認が要るもの」からも同じ確認画面を開く。依頼元の通知の番号を操作先の `asks[].request_ids` で照合し、回答には確認の `id` と `revision` を使う。設定は会話の場所に出し、開いている対象は `session.ts` の `picked` に `pcSettingsId()` の番号で持つ。拡張の歯車が付ける `?chrome=<プロファイルの印>` は、`place.ts` が同じ番号の場所に直す。

## 部品と CSS

- 描くときは `mount(container, node)` を使う。Shadow DOM の中でも普通のページでも、CSS を当て、周りのページの字や色を断つ。
- 部品の CSS は `<名前>.module.css` に書く。`<link>` や `<style>` ではなく `adoptedStyleSheets` で当たる。後から読み込んだ部品の分も届く。
- `rem` はビルドで 15px に直す。置いた先のページの字の大きさでは変わらない。TS の `style` に書いた `rem` は直らない。
- CSS の `url()` は使えない。画像は TS から import する。
- インラインの `<script>`・`eval`・外部サイトの読み込みは、拡張と localhost の CSP で止まる。
- Shadow DOM の中の要素は `document.querySelector` や `document.activeElement` では取れず、中のスクロールは `document` に届かない。`ref` か [system/dom.ts](system/dom.ts) を使う。
- 本体の画面では、幅を `@media` でなく `@container` で見る。CSS Modules は `@container` の名前もファイルごとに変えるので、名前は付けない。
- 会話や記録の文を HTML として入れない（`innerHTML` などは lint で止まる）。

## 成果物

[sagisysctl/shared/webui.py](../sagisysctl/shared/webui.py) の `build("web")`・`build("chrome")` が、今のソースからビルドして下の場所に置く。失敗したら理由を返し、成果物は前のまま残す。`locate()` は使える成果物の場所を返す。worktree からは切り替えられない。

- **Web 画面**（`env/webui/web/`）　`assets/` をそろえてから固定名の入口を置き換える。前の版の `assets/` は、使われなくなってから 7 日間残す。公開する入口は `vite.web.ts` の `PUBLIC` に加える。
- **Chrome 拡張**（`runtime/chrome/extension/dist/`）　画面だけを、Chrome に読み込んだ拡張の中に置き、フォルダごと入れ替える。Git では無視する。worktree では、`npm run build:chrome` の後に、その worktree の `runtime/chrome/extension/` を Chrome に読み込んで試せる。
  - 接続・停止、今のタブのサイトの許可、Chrome 自体の権限の取得、配信を待っているタブの案内と、会話が置いた操作の説明の表示と消去を扱う。ほかの設定の変更や配信の停止は Web 画面で行う。更新時は[画面を作り直してから拡張を再読み込みする](../docs/chrome.md#更新する)。
  - 入口は拡張の `popup.html` と `popup.js`。**状態・設定を開く歯車・「接続」「停止」のヘッダと、今のタブのサイトの許可はここに置き、React には移さない。** `dist/` がないか壊れていても、止めたり拒否したりできるようにするため。
  - 本体から取り込む `consent.js` などは、ビルドした時点のものが `popup.js` に入る。画面と本体は `chrome.storage` と `desk`（今のタブの担当）の電文だけでつながるので、その形を変えるときは、片方だけが新しい間も動くか確かめる。
- **依存**（`env/webui/dependencies/`）　`package-lock.json` か Node.js の版が変わったときだけ、npm のレジストリから取得する。
