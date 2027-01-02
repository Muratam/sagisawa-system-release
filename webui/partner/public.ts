/**
 * partner.js が外に見せる型。`npm run build:types` が .d.ts にする（dist/types/）。
 * 使い方は webui/readme.md の「公開する部品」
 */
import type { ConversationTarget } from "../elements/public.ts";

/**
 * 鷺沢システムとの接続。
 * - connecting: 最初の応答を待っている
 * - online: 読めている
 * - retrying: 切れて間もない。前回の内容を出したまま、自動でつなぎ直している
 * - offline: 切断が長引いているか、最初の読み込みに失敗した。自動で再接続を試みる
 * - signed-out: ログインが切れた。ログインし直すと、ページを読み込み直さなくても自動で接続が戻る
 * - forbidden: ユーザーとして見ていない。閲覧できるまで会話と下書きを隠す
 */
export type PartnerConnection = "connecting" | "online" | "retrying" | "offline" | "signed-out" | "forbidden";

/**
 * 今の会話の様子。
 * - unknown: まだ分からない
 * - missing: パートナーの一覧に無い（設定から外れたか、設定を読めない）
 * - preparing: 最初の会話を用意している
 * - ready: 話せる
 * - failed: AI につながらない。writable なら、発言を送るともう一度つなぐ
 * - stopped: 終わっている。再開は鷺沢システムの画面で行う
 */
export type PartnerConversation = "unknown" | "missing" | "preparing" | "ready" | "failed" | "stopped";

/**
 * 返答を得られなかった理由。unknown は AI に渡した後に切れて、処理したか分からない。wake は会話の復帰に失敗し、AI に届いていない。
 * interrupted は中断、limit は利用枠の上限、auth は AI のログイン切れ、busy は混雑、rejected は AI が発言を断った、closed は AI の接続が終わった、other はその他の理由
 */
export type PartnerFailure = "unknown" | "wake" | "interrupted" | "limit" | "auth" | "busy" | "rejected" | "closed" | "other";

/** ユーザーに見せる最後の返答（ほかの会話への返答は除く） */
export type PartnerReply = {
  /** 返答した発言の番号。同じ会話の中では、新しいほど大きい */
  id: number;
  /** 同じ文が伸びている間は同じ値。文字送りを続けるか、始め直すかを見分ける */
  key: string;
  /** 記号を除いた、字幕用の文。返答中は途中までの文（まだ無ければ ""） */
  text: string;
  /** 返答中か */
  pending: boolean;
  /** 返答中にしていること。文を書いている間と、終わった返答は null。ツールの text は AI が付けた説明（無ければ ""）、tool は名前 */
  activity: { kind: "thinking" } | { kind: "tool"; tool: string; text: string } | null;
  /** 返答を得られなかったか。resetsAt は、limit の復旧予定（UNIX 秒。分からなければ null） */
  failure: { reason: PartnerFailure; resetsAt: number | null } | null;
  /** 返答中に送った最後の追加指示が、伝わらなかった（failed）か、伝わったか分からない（unknown）。ほかは null */
  steer: "failed" | "unknown" | null;
};

/** 入力欄に添えたファイル */
export type PartnerAttachment = {
  /** detach に渡す番号 */
  id: number;
  name: string;
  /** 画像なら、その場で見せる URL（blob:）。画像でなければ null */
  preview: string | null;
  /** 転送の進み具合（0〜100）と、終わったか */
  percent: number;
  ready: boolean;
  /** too-large は 200 MiB を超えている、failed は転送できなかった。外すまで発言を送れない */
  error: "too-large" | "failed" | null;
};

/**
 * 今は送れない理由。上から順に優先する。
 * - offline: つながっていない（connection）
 * - restarting: ランタイムが再起動を待っている
 * - closed: 送れる会話が無い（conversation）
 * - uploading: 添付を転送している
 * - sending: 前の発言が届いたかを確かめている（outgoing）
 * - loading: 会話を読んでいる
 * - attachment: 転送に失敗した添付がある
 * - empty: 文も添付も無い
 */
export type PartnerBlock = "offline" | "restarting" | "closed" | "uploading" | "sending" | "loading" | "attachment" | "empty";

/**
 * 一度だけ短く出す知らせ。数秒で消える。
 * - refused・steer-refused: 発言・追加指示を断られ、文を入力欄に戻した
 * - renewed: 送る間にランタイムが再起動したので届けず、文を入力欄に戻した
 * - too-many-files: 添えられるのは 8 個までで、超えた分を外した
 * - files-lost: 戻した発言の添付は残っていない。選び直す
 */
export type PartnerNotice = { id: number; kind: "refused" | "steer-refused" | "renewed" | "too-many-files" | "files-lost" };

/** 今の様子。変わったときだけ新しい値になる。画面に出す文は入れない */
export type PartnerState = {
  connection: PartnerConnection;
  conversation: PartnerConversation;
  /** 鷺沢システムの画面で開く場所。`<sagisawa-system>` の openConversation に渡す。会話がまだ無ければ表の統括になる */
  target: ConversationTarget;
  /** 会話の履歴を読み終えたか。読み終えて reply が null なら、まだ一度も返答していない */
  loaded: boolean;
  /** 返答を待っている発言があるか */
  working: boolean;
  reply: PartnerReply | null;
  /** 送ってから、会話に出るまでの発言。unknown は届いたか分からない（自動では送り直さない） */
  outgoing: { text: string; state: "sending" | "sent" | "unknown" } | null;
  /** restore で入力欄に戻せる文。outgoing は届いたか分からない発言、reply は最後の返答（reply）を得られなかった発言か、伝わらなかった追加指示。無ければ null */
  restorable: "outgoing" | "reply" | null;
  /** 書けるか。偽の間は setDraft が効かない */
  writable: boolean;
  draft: string;
  /** 添付を足せるか。偽の間は attach が効かない */
  attachable: boolean;
  attachments: readonly PartnerAttachment[];
  /** 会話の交代や再起動で使えなくなって外した添付の名前。選び直すか、発言を送るまで残る */
  lostAttachments: readonly string[];
  /** 返答中の発言の送り方（返答中に追加できないときは null）。on なら次の発言、違えば今の返答への追加指示になる。fixed は、添付があるので次の発言にしかできない */
  later: { on: boolean; fixed: boolean } | null;
  block: PartnerBlock | null;
  notice: PartnerNotice | null;
};

/** 1 人のパートナーとの会話。どの関数も、切り離して渡してよい */
export type Partner = {
  readonly state: PartnerState;
  /** state が変わるたびに呼ぶ。戻り値で止める */
  subscribe(listener: () => void): () => void;
  /** 見せているか（既定は真）。偽の間は返答を読まず、会話の交代だけを長い間隔で追う。添付の転送は続ける */
  setActive(active: boolean): void;
  /** 間隔を待たずに読み直す */
  refresh(): void;
  /** もう使わない。下書きは、同じブラウザのタブで次に作ったときに戻る。転送中の添付は止める */
  dispose(): void;
  setDraft(text: string): void;
  /** 下書きと添付を送る。block があれば何もしない */
  send(): void;
  /** 返答中の発言を、次の発言として送るか。その返答が終わると元に戻る */
  setLater(on: boolean): void;
  /** restorable の文を、下書きの前に足す */
  restore(): void;
  attach(files: readonly File[]): void;
  detach(id: number): void;
};

/** partner.js の中身。id はパートナーの個体 ID。同じ id のものは、1 ページに 1 つだけ作る */
export type PartnerModule = { createPartner(id: string): Partner };
