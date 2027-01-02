/**
 * elements.js が外に見せる型。`npm run build:types` が .d.ts にする（dist/types/）。
 * 使い方は webui/readme.md の「公開する部品」
 */

/**
 * 会話の場所。host は別のホストの名前（このホストなら ""）、conversation が null なら、そのホストの今の表の統括。
 * 番号（id）は別の会話に振り直されることがあるので、いつも会話の識別子（link。ランタイムの再起動の後も同じ）と組で使う。link が "" なら、どの会話にも一致しない
 */
export type ConversationTarget = { host: string; conversation: { id: string; link: string } | null };

/** 開いている会話かホストが替わった。replace が真なら、履歴に積まずに今の場所を置き換える（開いていた会話が無くなって移ったとき） */
export type NavigateEvent = CustomEvent<{ target: ConversationTarget; replace: boolean }>;
/** 知らせることが変わった。bad は異常、ask はユーザーの対応待ち、null は無し。中身は知らせない */
export type AlertChangeEvent = CustomEvent<{ alert: "bad" | "ask" | null }>;

type Listener<E> = ((event: E) => void) | null;

/** 鷺沢システムの画面。置いた箱いっぱいに描く。1 ページに 1 つだけ置く */
export interface SagisawaSystemElement extends HTMLElement {
  /** 見せているか（既定は真）。偽の間は表示を消し、異常とユーザーの対応待ちだけを長い間隔で見張る。読んでいた位置と書きかけは残る */
  active: boolean;
  /** URL などで決まった場所を開く。navigate は起こさない */
  openConversation(target: ConversationTarget): void;
  /** 間隔を待たずに読み直す */
  refresh(): void;
  addEventListener(type: "navigate", listener: Listener<NavigateEvent>, options?: boolean | AddEventListenerOptions): void;
  addEventListener(type: "alertchange", listener: Listener<AlertChangeEvent>, options?: boolean | AddEventListenerOptions): void;
  addEventListener(type: string, listener: EventListenerOrEventListenerObject | null, options?: boolean | AddEventListenerOptions): void;
  removeEventListener(type: "navigate", listener: Listener<NavigateEvent>, options?: boolean | EventListenerOptions): void;
  removeEventListener(type: "alertchange", listener: Listener<AlertChangeEvent>, options?: boolean | EventListenerOptions): void;
  removeEventListener(type: string, listener: EventListenerOrEventListenerObject | null, options?: boolean | EventListenerOptions): void;
}

declare global {
  interface HTMLElementTagNameMap {
    "sagisawa-system": SagisawaSystemElement;
  }
}
