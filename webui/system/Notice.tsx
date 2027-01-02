/** 会話どうしのやり取り（届いた発言と、ほかの会話への返答）とランタイムの通知の行。どの役割の会話でもこの部品で出す */
import { memo, useMemo } from "react";
import type { FoldItem } from "./fold.ts";
import type { Block, Inline } from "../core/markdown.ts";
import { FoldRow } from "./Fold.tsx";
import { Markdown } from "./Markdown.tsx";
import md from "../shared/components/Markdown.module.css";
import type { Message } from "../core/api.ts";
import { toQuoted } from "./Bubbles.tsx";
import s from "./system.module.css";


/** 記号を除いた文字。閉じていない太字やコードの記号も除く */
const bare = (xs: readonly Inline[]): string => xs.map((x) => (x.t === "b" ? bare(x.children) : x.t === "text" ? x.text.replace(/\*\*|`+/g, "") : x.text)).join("");
const PEEK = 200;
/** 見出しの行に出す 1 行目。区切り線など、文字の無い行は飛ばす */
function firstLine(blocks: readonly Block[]): string {
  for (const b of blocks) {
    const text = b.k === "code" || b.k === "mermaid" ? b.code : b.k === "table" ? b.head.map(bare).join(" ") : b.k === "list" ? bare(b.list.items[0]?.inl ?? []) : b.k === "choices" ? b.opts[0] : bare(b.inl);
    const line = text.split("\n").find((x) => /[\p{L}\p{N}\p{S}]/u.test(x.replace(/^[\s>]+/, "")));
    if (line) return line.replace(/^[\s>]+/, "").trim().slice(0, PEEK);
  }
  return "";
}

/** 開いた行の本文。縦線は FoldRow が引く */
const Quote = memo(function Quote({ blocks }: { blocks: readonly Block[] }) {
  return (
    <div className={`${s.quote} ${md.body}`}>
      <Markdown blocks={blocks} />
    </div>
  );
});

/** 畳んだ 1 行。本文はどれも文章なので整えて出す（コマンドの出力は Job.tsx が出す）。report は報告した相手の番号か、返答の宛先。title は通知の題（なければ ""）、bad は失敗を知らせる通知か、plain は本文の 1 行目を出さないか */
export function Notice({ m, text = m.text, report, title = "", bad = false, plain = false }: { m: Message; text?: string; report: string; title?: string; bad?: boolean; plain?: boolean }) {
  const blocks = useMemo(() => toQuoted(text), [text]);
  const peek = useMemo(() => (plain ? "" : firstLine(blocks)), [plain, blocks]);
  const it = useMemo<FoldItem>(
    () => ({ key: String(m.id), icon: report ? "agent" : "bell", name: report || "通知", tone: bad ? "err" : "plain", parts: [], bg: null, desc: title ? { text: title } : null, peek, at: m.received_at }),
    [m.id, m.received_at, report, title, bad, peek],
  );
  const body = useMemo(() => (blocks.length ? <Quote blocks={blocks} /> : null), [blocks]);
  return (
    <div data-notice>
      <FoldRow it={it} extra={body} />
    </div>
  );
}
