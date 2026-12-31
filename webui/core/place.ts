/** 会話の場所と、それを表す URL のクエリ。ポータル（/portal/system）でも localhost（/）でも同じ形 */

import type { ConversationTarget } from "../elements/public.ts";

export type { ConversationTarget };
/** 会話を指す組。番号と識別子（link）をいつも一緒に使う */
export type Place = NonNullable<ConversationTarget["conversation"]>;

/** 画面の状態を持つクエリ。run は前の版のリンクの印で、読まずに外す */
const KEYS = ["run", "on", "open", "link"];

/**
 * クエリから場所を読む。番号の形が違えば表の統括にし、link が欠けているか形が違えば「開けない」と出す（link: ""）。
 * 形の違うホストの名前は、このホストのものとして開かず、知らないホストとして断る（host: "?"）
 */
export function targetFromQuery(search: string): ConversationTarget {
  const p = new URLSearchParams(search);
  const [on, id, link] = ["on", "open", "link"].map((x) => p.get(x) ?? "");
  return {
    host: !on || /^[a-z0-9][a-z0-9-]{0,31}$/.test(on) ? on : "?",
    conversation: /^(C|A|AN|SV|P|T|J)[1-9][0-9]{0,8}$/.test(id) ? { id, link: /^[0-9a-f]{32}$/.test(link) ? link : "" } : null,
  };
}

/** 場所を表すクエリ（"?…" か ""）。今のクエリ（current）のほかの名前は残す */
export function queryOfTarget({ host, conversation }: ConversationTarget, current = ""): string {
  const p = new URLSearchParams([...(host ? [["on", host]] : []), ...(conversation ? [["open", conversation.id], ["link", conversation.link]] : []), ...[...new URLSearchParams(current)].filter(([k]) => !KEYS.includes(k))]);
  return p.size ? `?${p}` : "";
}
