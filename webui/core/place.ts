/** 会話の場所と、それを表す URL のクエリ。ポータル（/portal/system）でも localhost（/）でも同じ形。Chrome の設定の場所（chrome）は localhost だけで使う */

import type { ConversationTarget } from "../elements/public.ts";

export type { ConversationTarget };
/** 会話を指す組。番号と識別子（link）をいつも一緒に使う。URL から開いた Chrome の設定は、番号が pcSettingsId で、link は "" */
export type Place = NonNullable<ConversationTarget["conversation"]>;

/** PC 操作の対象: Chrome と Computer Use（Child Session を含む） */
export type PcFeature = "chrome" | "apps";
/** PC 操作の設定の画面の番号。操作先のホスト（このホストなら ""）と対象、Chrome ならプロファイル（番号が分からなければ ""）を含む */
export const pcSettingsId = (machine: string, feature: PcFeature, profile = "") => `pc:${machine}/${feature}/${profile}`;
/** PC 操作の設定の画面なら、その操作先と対象 */
export function pcSettingsOf(id: string | null): { machine: string; feature: PcFeature; profile: string } | null {
  const [, machine, feature, profile] = /^pc:([^/]*)\/(chrome|apps)\/(.*)$/.exec(id ?? "") ?? [];
  return machine === undefined ? null : { machine, feature: feature as PcFeature, profile };
}

/** 画面の状態を持つクエリ。run は前の版のリンクの印で、読まずに外す */
const KEYS = ["run", "on", "open", "link", "chrome"];

/**
 * クエリから場所を読む。番号の形が違えば表の統括にし、link が欠けているか形が違えば「開けない」と出す（link: ""）。
 * 形の違うホストの名前は、このホストのものとして開かず、知らないホストとして断る（host: "?"）。
 * chrome は、設定を開く Chrome のプロファイルの印（拡張の歯車が付ける）。形が違えば、番号と同じように表の統括にする
 */
export function targetFromQuery(search: string): ConversationTarget {
  const p = new URLSearchParams(search);
  const [on, id, link, chrome] = ["on", "open", "link", "chrome"].map((x) => p.get(x) ?? "");
  const host = !on || /^[a-z0-9][a-z0-9-]{0,31}$/.test(on) ? on : "?";
  if (/^(C|A|AN|SV|P|T|J)[1-9][0-9]{0,8}$/.test(id)) return { host, conversation: { id, link: /^[0-9a-f]{32}$/.test(link) ? link : "" } };
  return { host, conversation: /^[0-9a-f]{8}$/.test(chrome) ? { id: pcSettingsId(host, "chrome", chrome), link: "" } : null };
}

/** 場所を表すクエリ（"?…" か ""）。今のクエリ（current）のほかの名前は残す */
export function queryOfTarget({ host, conversation }: ConversationTarget, current = ""): string {
  const settings = pcSettingsOf(conversation?.id ?? null);
  const at = settings ? [["chrome", settings.profile]] : conversation ? [["open", conversation.id], ["link", conversation.link]] : [];
  const p = new URLSearchParams([...(host ? [["on", host]] : []), ...at, ...[...new URLSearchParams(current)].filter(([k]) => !KEYS.includes(k))]);
  return p.size ? `?${p}` : "";
}
