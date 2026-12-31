/**
 * 起動時の指示文とツールの定義を、整形して描く前の形にする。描くのは Prompt.tsx。
 * 渡した文字列を読み解くだけなので、形が変わっていれば読み解かず、その場所に原文のまま出す（内容が黙って抜けないように）
 */
import { parseMarkdown, type Block, type Inline, type ListNode } from "../core/markdown.ts";

/** raw は元の文。parsePrompt の raw を順につなぐと、渡した文と一致する */
export type Part =
  | { k: "text"; raw: string }
  | { k: "section"; raw: string; level: number; title: string; body: string }
  /** 登録プロジェクトのはずだが、表にできない */
  | { k: "unread"; raw: string }
  | { k: "projects"; raw: string; lead: string; rows: Project[] }
  | { k: "duty"; raw: string; rows: { name: string; value: string }[] };
/** items は name のほかの項目。文字列でない値は JSON のまま */
export type Project = { name: string; items: [key: string, value: string][] };
export type Body = { k: "md"; blocks: Block[] } | { k: "raw"; text: string };

const lines = (text: string): string[] => text.match(/[^\n]*\n|[^\n]+$/g) ?? [];
/** core/markdown.ts の囲みと同じ決まり（行の頭の ``` だけ。閉じていなければ終わりまで） */
const FENCE = /^```/;
const FENCE_END = /^```[ \t]*\n?$/;
const HEADING = /^(#{1,2})\s+(\S.*)\n?$/;
const PROJECTS = "【登録プロジェクト】";
const DUTY = /^(担当|作業場所): /;

const isObject = (x: unknown): x is Record<string, unknown> => typeof x === "object" && x !== null && !Array.isArray(x);

function parseProjects(raw: string): Part {
  const unread: Part = { k: "unread", raw };
  const at = raw.indexOf("\n[");
  if (at < 0) return unread;
  const json = raw.slice(at + 1).trim();
  let list: unknown;
  try {
    list = JSON.parse(json);
  } catch {
    return unread;
  }
  // 重なった項目など、読むと変わるものは表にしない
  if (JSON.stringify(list) !== json.replace(/("(?:[^"\\]|\\.)*")|\s+/g, "$1")) return unread;
  if (!Array.isArray(list)) return unread;
  const rows: Project[] = [];
  for (const x of list) {
    if (!isObject(x) || typeof x.name !== "string") return unread;
    rows.push({ name: x.name, items: Object.entries(x).filter(([k]) => k !== "name").map(([k, v]) => [k, typeof v === "string" ? v : JSON.stringify(v)]) });
  }
  return { k: "projects", raw, lead: raw.slice(0, at), rows };
}

const parseDuty = (raw: string): Part => ({
  k: "duty",
  raw,
  rows: raw.trimEnd().split("\n").map((line) => {
    const at = line.indexOf(": ");
    return at > 0 ? { name: line.slice(0, at), value: line.slice(at + 2) } : { name: "", value: line };
  }),
});

/** 指示文を、大きい見出し（# と ##）・登録プロジェクト・担当と作業場所で分ける */
export function parsePrompt(text: string): Part[] {
  const out: Part[] = [];
  const all = lines(text);
  let fenced = false;
  let blank = true;
  for (let i = 0; i < all.length; ) {
    const line = all[i];
    if (!fenced && blank && (line.startsWith(PROJECTS) || DUTY.test(line))) {
      let end = i + 1;
      while (end < all.length && all[end].trim()) end++;
      while (end < all.length && !all[end].trim()) end++;
      const raw = all.slice(i, end).join("");
      out.push(line.startsWith(PROJECTS) ? parseProjects(raw) : parseDuty(raw));
      i = end;
      continue;
    }
    const h = fenced ? null : HEADING.exec(line);
    const last = out.at(-1);
    if (h) out.push({ k: "section", raw: line, level: h[1].length, title: h[2], body: "" });
    else if (last?.k === "section") {
      last.raw += line;
      last.body += line;
    } else if (last?.k === "text") last.raw += line;
    else out.push({ k: "text", raw: line });
    fenced = fenced ? !FENCE_END.test(line) : FENCE.test(line);
    blank = !line.trim();
    i++;
  }
  return out;
}

/** リンクはデータとして扱い、行き先も見えるように書いてあるまま出す */
const still = (xs: readonly Inline[]): Inline[] =>
  xs.map((x) => (x.t === "a" ? { t: "text", text: x.text === x.href ? x.href : `[${x.text}](${x.href})` } : x.t === "b" ? { ...x, children: still(x.children) } : x));
const stillList = (l: ListNode): ListNode => ({ ...l, items: l.items.map((it) => ({ ...it, inl: still(it.inl), lists: it.lists.map(stillList) })) });
function stillBlock(b: Block): Block {
  if (b.k === "p" || b.k === "h") return { ...b, inl: still(b.inl) };
  if (b.k === "list") return { ...b, list: stillList(b.list) };
  if (b.k === "table") return { ...b, head: b.head.map(still), rows: b.rows.map((r) => r.map(still)) };
  return b;
}

/** 原文に無い文字で、必ず合わなくする */
const WRONG = "\0";
/** パスの ** の間（web/** と docs/** など）を太字と読むと、** が黙って消える */
const GLOB = /^[\s/.,]|[\s/]$/;
const seenInline = (xs: readonly Inline[]): string =>
  xs.map((x) => {
    if (x.t !== "b") return x.text;
    const text = seenInline(x.children);
    return GLOB.test(text) ? WRONG : text;
  }).join("");
const seenList = (l: ListNode): string => l.items.map((it, i) => (l.ordered ? l.start + i : "") + seenInline(it.inl) + it.cont.join("") + it.lists.map(seenList).join("")).join("");
/** 画面に出る文字。知らない形は空にして、原文と合わないようにする */
const seen = (b: Block): string => (b.k === "p" || b.k === "h" ? seenInline(b.inl) : b.k === "list" ? seenList(b.list) : b.k === "table" ? [b.head, ...b.rows].flat().map(seenInline).join("") : "");
/** 空白と、整形で消える記号を除く */
const squash = (text: string): string => text.replace(/[\s#*`|:+.)-]/g, "");

function parseProse(text: string): Body[] {
  if (!text.trim()) return [];
  const blocks = parseMarkdown(text).map(stillBlock);
  // 番号の飛んだ並びや字下げした囲みなど、整形すると変わる文は原文のまま
  const same = !/^[ \t]*(```|~~~)/m.test(text) && squash(blocks.map(seen).join("")) === squash(text);
  return [same ? { k: "md", blocks } : { k: "raw", text: text.replace(/^\n+|\n+$/g, "") }];
}

/** 文を描く形にする。囲みは、答えのボタン（choices）も含めてコードとして出す */
export function parseBody(text: string): Body[] {
  const out: Body[] = [];
  const all = lines(text);
  let prose = "";
  for (let i = 0; i < all.length; i++) {
    if (!FENCE.test(all[i])) {
      prose += all[i];
      continue;
    }
    out.push(...parseProse(prose));
    prose = "";
    let end = i + 1;
    while (end < all.length && !FENCE_END.test(all[end])) end++;
    out.push({ k: "md", blocks: [{ k: "code", lang: all[i].slice(3).trim(), code: all.slice(i + 1, end).join("").replace(/\n$/, "") }] });
    i = end;
  }
  out.push(...parseProse(prose));
  return out;
}

/** need の null は不明。rest は、説明と型のほかの項目（下限・選べる値・入れ子の型など）の JSON（無ければ ""） */
export type Arg = { name: string; type: string; need: boolean | null; description: string; rest: string };
/** args の null は、引数を読み解けない。more は、表に出していない項目があるか */
export type ToolView = { name: string; description: string; args: Arg[] | null; more: boolean };

const SCHEMAS = ["inputSchema", "input_schema", "parameters"];

function parseArg(name: string, x: unknown, need: boolean | null): Arg {
  if (!isObject(x)) return { name, type: "", need, description: "", rest: JSON.stringify(x) };
  const rest = { ...x };
  const type = typeof x.type === "string" ? x.type : Array.isArray(x.type) && x.type.every((t) => typeof t === "string") ? x.type.join(" | ") : "";
  if (type) delete rest.type;
  const description = typeof x.description === "string" ? x.description : "";
  if (description) delete rest.description;
  return { name, type, need, description, rest: Object.keys(rest).length ? JSON.stringify(rest) : "" };
}

/** 項目は AI ごとに違うので、決めた形でないものは more か null にして、元の JSON で見せる */
export function viewTool(tool: unknown): ToolView {
  if (!isObject(tool)) return { name: "", description: "", args: null, more: true };
  const key = SCHEMAS.find((k) => k in tool);
  const schema = key ? tool[key] : undefined;
  const name = typeof tool.name === "string" ? tool.name : "";
  const description = typeof tool.description === "string" ? tool.description : "";
  let more = !name || ("description" in tool && typeof tool.description !== "string") || Object.keys(tool).some((k) => k !== "name" && k !== "description" && k !== key);
  if (!isObject(schema) || schema.type !== "object" || ("properties" in schema && !isObject(schema.properties))) return { name, description, args: null, more: true };
  const properties = isObject(schema.properties) ? schema.properties : {};
  const required = schema.required ?? [];
  const known = Array.isArray(required);
  more ||= !known || required.some((k) => typeof k !== "string" || !Object.hasOwn(properties, k));
  more ||= Object.keys(schema).some((k) => !["type", "properties", "required", "$schema"].includes(k) && !(k === "additionalProperties" && schema[k] === false));
  return { name, description, args: Object.entries(properties).map(([k, x]) => parseArg(k, x, known ? required.includes(k) : null)), more };
}
