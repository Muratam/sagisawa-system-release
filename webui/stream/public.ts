/**
 * stream.js が外に見せる型。`npm run build:types` が .d.ts にする（dist/types/）。
 * 使い方は webui/readme.md の「公開する部品」
 */

/**
 * 視聴の様子。closed のほかは、どれも自動でつなぎ直し続ける。
 * - connecting: 最初の接続を試みている
 * - playing: 映像と音声が届いている
 * - reconnecting: 切れたか、管理ホストか合成ホストと通信できない
 * - missing: その名前の配信がない。作られれば映る
 * - signed-out: ログインが切れた
 * - failed: 断られたか、映像の経路が通らない
 * - closed: 視聴していない（閉じた。要素では、active が偽か name が空のときも）
 */
export type StreamStatus = "connecting" | "playing" | "reconnecting" | "missing" | "signed-out" | "failed" | "closed";

/** host は配信を管理するホストの名前。省くか空なら、このホスト。signal で中断すると、つながった後でも閉じる */
export type StreamOptions = { name: string; host?: string; signal?: AbortSignal };

export type StreamConnection = {
  /** つなぎ直しても同じもの。中のトラックだけが替わる */
  readonly mediaStream: MediaStream;
  readonly status: StreamStatus;
  /** status が変わるたびに呼ぶ。戻り値で止める */
  subscribe(listener: () => void): () => void;
  /** 視聴だけをやめる。配信は続く */
  close(): void;
};

/** openStream の失敗。failed には、通信の失敗と時間切れも入る */
export interface StreamError extends Error {
  readonly code: "missing" | "signed-out" | "failed";
}

/** stream.js の中身。読み込むと `<sagisawa-system-stream>` も使える */
export type StreamModule = {
  /** 最初につながったら解決し、以後は切れても自動でつなぎ直す。最初の 1 回でつながらなければ StreamError、中断されれば signal の理由で失敗する */
  openStream(options: StreamOptions): Promise<StreamConnection>;
};

type Listener = ((event: Event) => void) | null;

/**
 * 配信を映して鳴らす要素。親の大きさいっぱいに広がる。配信がないときや切れたときも例外は投げず、status で示す。
 * name・host・volume・muted・fit・active は、同じ名前の属性でも指定できる（視聴をやめる属性は active="false"）。
 */
export interface SagisawaSystemStreamElement extends HTMLElement {
  name: string;
  /** 配信を管理するホストの名前。空なら、このホスト */
  host: string;
  /** 0〜1。既定は 1。実際の音量は muted ? 0 : volume * gain */
  volume: number;
  muted: boolean;
  /** 既定は contain */
  fit: "contain" | "cover" | "fill";
  /** 視聴するか。既定は真 */
  active: boolean;
  /** 一時的な倍率。0〜1。既定は 1。fade の途中でも、行き先の値を返す */
  gain: number;
  /** gain を ms ミリ秒かけて変える */
  fade(gain: number, ms: number): void;
  /** 音声の出力先（MediaDeviceInfo の deviceId）。空なら既定。選べないブラウザと、見つからない出力先では変わらない */
  sinkId: string;
  readonly status: StreamStatus;
  /** 自動再生の制限で音だけが止まっている。ページが最初に操作されると鳴り始める */
  readonly soundBlocked: boolean;
  /** statuschange は、status か soundBlocked が変わったときに起きる */
  addEventListener(type: "statuschange", listener: Listener, options?: boolean | AddEventListenerOptions): void;
  addEventListener(type: string, listener: EventListenerOrEventListenerObject | null, options?: boolean | AddEventListenerOptions): void;
  removeEventListener(type: "statuschange", listener: Listener, options?: boolean | EventListenerOptions): void;
  removeEventListener(type: string, listener: EventListenerOrEventListenerObject | null, options?: boolean | EventListenerOptions): void;
}

declare global {
  interface HTMLElementTagNameMap {
    "sagisawa-system-stream": SagisawaSystemStreamElement;
  }
}
