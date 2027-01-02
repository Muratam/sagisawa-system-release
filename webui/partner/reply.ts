/** 履歴と経過から、字幕に出す最後の返答を決める（DOM と通信に触らない） */
import type { Call, Message } from "../core/api.ts";
import { parseMarkdown, type Inline, type ListNode } from "../core/markdown.ts";
import { replyTo, type Progresses } from "../core/model.ts";
import type { PartnerFailure, PartnerReply } from "./public.ts";

const inline = (xs: readonly Inline[]): string => xs.map((x) => (x.t === "b" ? inline(x.children) : x.text)).join("");
const list = (l: ListNode, pad = ""): string => l.items.map((it, i) => [`${pad}${l.ordered ? `${l.start + i}. ` : "・"}${inline(it.inl)}`, ...it.cont.map((x) => `${pad}  ${x}`), ...it.lists.map((x) => list(x, `${pad}  `))].join("\n")).join("\n");

/** 本文の Markdown を、記号の無い文字だけの文にする */
const plainText = (text: string): string =>
  parseMarkdown(text)
    .map((b) => (b.k === "p" || b.k === "h" ? inline(b.inl) : b.k === "list" ? list(b.list) : b.k === "table" ? [b.head, ...b.rows].map((r) => r.map(inline).join("　")).join("\n") : b.k === "choices" ? b.opts.map((x) => `・${x}`).join("\n") : b.k === "mermaid" ? "（図）" : b.code))
    .join("\n");

const REASONS: readonly PartnerFailure[] = ["wake", "interrupted", "limit", "auth", "busy", "rejected", "closed"];
const failureOf = (m: Message): PartnerReply["failure"] =>
  m.status === "unknown" ? { reason: "unknown", resetsAt: null } : m.status === "failed" ? { reason: REASONS.find((x) => x === m.reason) ?? "other", resetsAt: m.reason === "limit" && m.resets_at ? Date.parse(m.resets_at) / 1000 : null } : null;

/** 最後の返答と、そのうち入力欄に戻せる文（返答を得られなかったユーザーの発言と、伝わらなかった追加指示。無ければ ""） */
export type Last = { reply: PartnerReply; lost: string };

/** ユーザーに見せる最後の返答（ほかの会話へ返すものは除く）。無ければ null */
export function lastReply(messages: readonly Message[], progress: Progresses, calls: readonly Call[]): Last | null {
  const m = messages.findLast((x) => !replyTo(x, calls, true) && (x.status !== "pending" || x.started_at));
  if (!m) return null;
  const steps = progress[m.id]?.steps ?? [];
  const said = steps.filter((x) => x.kind === "text" && x.text.trim());
  const pending = m.status === "pending";
  // 書いている途中の文は、ツールを使うと経過へ移る。移っても同じ文として扱う
  const now = pending ? (progress[m.id]?.draft ?? "") : (m.answer ?? "");
  const text = now.trim() ? now : (said.at(-1)?.text ?? "");
  const tool = steps.findLast((x) => x.kind === "tool" && x.state === "running");
  const steer = steps.findLast((x) => x.kind === "steer");
  const failure = failureOf(m);
  return {
    reply: {
      id: m.id,
      key: `${m.id}/${now.trim() ? said.length : said.length - 1}`,
      text: plainText(text),
      pending,
      activity: !pending ? null : tool ? { kind: "tool", tool: tool.tool, text: tool.text } : now.trim() ? null : { kind: "thinking" },
      failure,
      steer: steer?.state === "failed" || steer?.state === "unknown" ? steer.state : null,
    },
    lost: [failure && m.source === "user" ? m.text : "", steer?.state === "failed" ? steer.text : ""].filter(Boolean).join("\n"),
  };
}
