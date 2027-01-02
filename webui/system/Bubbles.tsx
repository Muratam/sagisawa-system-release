/** 会話の吹き出し（発言と AI の文）。上の行は「名前 様子・時刻」 */
import { createContext, memo, use, useMemo, useRef } from "react";
import { parseInline, parseMarkdown, type Block, type ListNode } from "../core/markdown.ts";
import { hhmm } from "../core/format.ts";
import { UserFace } from "../shared/components/Identity.tsx";
import { Markdown } from "./Markdown.tsx";
import md from "../shared/components/Markdown.module.css";
import { providerName } from "../core/model.ts";
import { Face, MeContext, Named, PartnerFace } from "./parts.tsx";
import { useSmooth } from "./smooth.ts";
import s from "./system.module.css";

/** 発言した相手。provider は AI の種類（人か、分からなければ null）。name が "" ならユーザーで、名前と顔は MeContext から出す */
export type Who = { name: string; provider: string | null };
export const ME: Who = { name: "", provider: null };

/** ユーザーの返事を待っている印 */
export const Turn = () => (
  <span className={s.asks}>
    <Named name={use(MeContext).name} tail="の番" />
  </span>
);

/** asks は名前の横にユーザーの番の印を出すか */
function Meta({ name, at, note, asks }: { name: string; at?: string | null; note: string; asks: boolean }) {
  const when = [note, at ? hhmm(at) : ""].filter(Boolean).join("・");
  return (
    <span className={s.when}>
      <span className={s.speaker}>{name}</span>
      {asks ? <Turn /> : null}
      {when ? <span className={s.time}>{when}</span> : null}
    </span>
  );
}

/** 答えの候補（choices の囲み）は、ボタンにせず箇条書きで読ませる */
const plain = (b: Block): Block => (b.k === "choices" ? { k: "list", list: { ordered: false, start: 1, items: b.opts.map((text) => ({ inl: [{ t: "text", text }], cont: [], lists: [] })) } } : b);
/** 文を、描く形にする（返答・タスクの依頼・報告・判断待ちで同じ） */
export const toBlocks = (text: string): Block[] => parseMarkdown(text).map(plain);

/** 箇条書きの続きの行も、太字やコードを整える（Markdown は文字のまま出す） */
const joined = (l: ListNode): ListNode => ({ ...l, items: l.items.map((it) => ({ inl: it.cont.length ? [...it.inl, ...parseInline(`\n${it.cont.join("\n")}`)] : it.inl, cont: [], lists: it.lists.map(joined) })) });
/** ほかの会話から届いた文と、会話どうしのやり取りの行 */
export const toQuoted = (text: string): Block[] => toBlocks(text).map((b) => (b.k === "list" ? { ...b, list: joined(b.list) } : b));

function Received({ text }: { text: string }) {
  return <Markdown blocks={useMemo(() => toQuoted(text), [text])} />;
}

function Whole({ text }: { text: string }) {
  return <Markdown blocks={useMemo(() => toBlocks(text), [text])} />;
}

/** 1 つのブロック。文が伸びても、変わらないブロックは描き直さない */
const Part = memo(function Part({ block }: { block: Block }) {
  return <Markdown blocks={[block]} />;
});

/** 開いている会話のパートナー。返答の名前と顔を、AI の種類の代わりにこれで出す（パートナーの会話でなければ null） */
export const Self = createContext<{ name: string; icon: string } | null>(null);

type Said = { provider: string; at?: string | null; note?: string; asks?: boolean };

/** AI の文の吹き出し。root は文を直に入れる要素、fresh は生成途中の文か */
function Frame({ provider, at, note = "", asks = false, root, fresh = false, hidden, children }: Said & { root?: React.Ref<HTMLDivElement>; fresh?: boolean; hidden?: boolean; children: React.ReactNode }) {
  const self = use(Self);
  return (
    <div className={s.msg} data-bubble hidden={hidden}>
      {self ? <PartnerFace icon={self.icon} className={s.avatar} /> : <Face provider={provider} className={s.avatar} />}
      <div className={s.col}>
        <Meta name={self?.name ?? providerName(provider)} at={at} note={note} asks={asks} />
        <div ref={root} className={`${s.bubble} ${s.answer} ${md.body}${fresh ? ` ${s.fresh}` : ""}`}>
          {children}
        </div>
      </div>
    </div>
  );
}

/** 生成途中の文。少しずつ出す。書き始めで出せる文字がまだ無い間は、空の吹き出しを出さない */
function Draft({ text, ...said }: Said & { text: string }) {
  const root = useRef<HTMLDivElement>(null);
  const blocks = useSmooth(text, toBlocks, root);
  return (
    <Frame {...said} root={root} fresh hidden={!blocks.length}>
      {blocks.map((b, i) => (
        <Part key={i} block={b} />
      ))}
    </Frame>
  );
}

/** draft は生成途中の文か */
export function Answer({ text, draft = false, ...said }: Said & { text: string; draft?: boolean }) {
  if (!text.trim()) return null;
  if (draft) return <Draft text={text} {...said} />;
  return (
    <Frame {...said}>
      <Whole text={text} />
    </Frame>
  );
}

/** 届いた発言。AI から届いた文は整え、ユーザーの文は書いたままの文字で出す（provider の有無で見分ける）。above は文の上に出すもの（付けた画像）、children は文の下 */
export function UserBubble({ who = ME, text, at, waiting = false, note = "", asks = false, above, children }: { who?: Who; text: string; at?: string | null; waiting?: boolean; note?: string; asks?: boolean; above?: React.ReactNode; children?: React.ReactNode }) {
  const me = use(MeContext);
  return (
    <div className={`${s.msg} ${s.user}`} data-bubble>
      {who.provider === null ? <UserFace icon={who.name ? "" : me.icon} className={s.avatar} /> : <Face provider={who.provider} className={s.avatar} />}
      <div className={s.col}>
        <Meta name={who.name || me.name} at={at} note={note} asks={asks} />
        {above}
        {text ? (
          <div className={`${s.bubble} ${s.userText} ${who.provider === null ? "" : md.body}`} data-waiting={waiting || undefined}>
            {who.provider === null ? text : <Received text={text} />}
          </div>
        ) : null}
        {children}
      </div>
    </div>
  );
}
