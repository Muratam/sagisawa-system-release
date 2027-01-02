/**
 * 会話の本文の小さな Markdown を、描く前の形（ブロックとインラインの列）にする。描くのは shared/components/Markdown.tsx（React が文字として出す。innerHTML は使わない）。
 * 扱う書き方: ``` の囲み（```choices は答えのボタン、```mermaid は図、ほかはコード。閉じていない囲みは終わりまでコード）・# の見出し・表（| a | b | と |---|）・箇条書き（-・*・+・1.。字下げで入れ子）・
 * `code`・**太字**・[文](URL)・裸の URL。リンクは http(s) だけ（javascript: などは文字のまま）。
 */

export type Inline =
  | { t: "text"; text: string }
  | { t: "code"; text: string }
  | { t: "b"; children: Inline[] }
  | { t: "a"; text: string; href: string };

type ListItem = { inl: Inline[]; /** 字下げした続きの行 */ cont: string[]; lists: ListNode[] };
export type ListNode = { ordered: boolean; start: number; items: ListItem[] };

export type Block =
  | { k: "p"; inl: Inline[] }
  | { k: "h"; inl: Inline[] }
  | { k: "code"; lang: string; code: string }
  | { k: "mermaid"; code: string }
  | { k: "choices"; opts: string[] }
  | { k: "table"; head: Inline[][]; rows: Inline[][][] }
  | { k: "list"; list: ListNode };

/** 答えのボタンの数の上限（1 行 1 つ） */
const MAX_CHOICES = 8;

const INLINE = /(`[^`\n]+`|\*\*[^*\n]+\*\*|\[[^\]\n]+\]\(https?:\/\/[^\s)]+\)|https?:\/\/[^\s<>()「」『』、。）]+)/g;

export function parseInline(text: string): Inline[] {
  const out: Inline[] = [];
  let pos = 0;
  for (const m of text.matchAll(INLINE)) {
    const at = m.index ?? 0;
    if (at > pos) out.push({ t: "text", text: text.slice(pos, at) });
    const s = m[0];
    if (s[0] === "`") out.push({ t: "code", text: s.slice(1, -1) });
    else if (s[0] === "*") out.push({ t: "b", children: parseInline(s.slice(2, -2)) }); // 太字の中のリンクも
    else if (s[0] === "[") {
      const k = s.indexOf("](");
      out.push({ t: "a", text: s.slice(1, k), href: s.slice(k + 2, -1) });
    } else out.push({ t: "a", text: s, href: s });
    pos = at + s.length;
  }
  if (pos < text.length) out.push({ t: "text", text: text.slice(pos) });
  return out;
}

const TABLE_SEP = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;
const LIST_ITEM = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;
const HEADING = /^#{1,6}\s+(.*)$/;
const FENCE = /^```([^\n]*)\n([\s\S]*?)^```[ \t]*$/gm;
/** 閉じていない ``` の囲みの始まり（CommonMark と同じく、文の終わりまでをコードにする。本文を途中で切ったときなど） */
const OPEN_FENCE = /^```([^\n]*)(?:\n|$)/m;

const cells = (line: string) =>
  line
    .trim()
    .replace(/^\|/, "")
    .replace(/\|$/, "")
    .split("|")
    .map((c) => parseInline(c.trim()));

function newList(ordered: boolean, mark: string): ListNode {
  return { ordered, start: ordered ? parseInt(mark, 10) || 1 : 1, items: [] };
}

/** 箇条書きの行の並び → 入れ子の並び（字下げ 2 つで 1 段深く。同じ深さで番号つきと記号が入れ替わったら別の並び） */
function parseList(lines: string[]): ListNode[] {
  const roots: ListNode[] = [];
  const stack: { indent: number; node: ListNode }[] = [];
  let last: ListItem | null = null;
  for (const line of lines) {
    const m = LIST_ITEM.exec(line);
    if (!m) {
      if (last) last.cont.push(line.trim());
      continue;
    }
    const indent = m[1].replace(/\t/g, "  ").length;
    const ordered = /\d/.test(m[2]);
    while (stack.length && indent < stack[stack.length - 1].indent) stack.pop();
    let top = stack[stack.length - 1];
    if (top && indent === top.indent && top.node.ordered !== ordered) {
      stack.pop();
      const parent = stack[stack.length - 1];
      const owner = parent ? parent.node.items[parent.node.items.length - 1] : undefined;
      const node = newList(ordered, m[2]);
      (owner ? owner.lists : roots).push(node);
      top = { indent, node };
      stack.push(top);
    } else if (!top || indent > top.indent) {
      const node = newList(ordered, m[2]);
      (top && last ? last.lists : roots).push(node);
      top = { indent, node };
      stack.push(top);
    }
    const item: ListItem = { inl: parseInline(m[3]), cont: [], lists: [] };
    top.node.items.push(item);
    last = item;
  }
  return roots;
}

/** ``` の囲みの外の文 → 段落・見出し・表・箇条書き */
function parseProse(part: string, out: Block[]) {
  const lines = part.split("\n");
  let para: string[] = [];
  const flush = () => {
    const t = para.join("\n").replace(/^\n+|\n+$/g, "");
    para = [];
    if (t.trim()) out.push({ k: "p", inl: parseInline(t) });
  };
  for (let k = 0; k < lines.length; ) {
    const line = lines[k];
    if (!line.trim()) {
      flush();
      k++;
      continue;
    }
    const h = HEADING.exec(line);
    if (h) {
      flush();
      out.push({ k: "h", inl: parseInline(h[1]) });
      k++;
      continue;
    }
    if (line.trim().startsWith("|") && k + 1 < lines.length && TABLE_SEP.test(lines[k + 1]) && lines[k + 1].includes("-")) {
      flush();
      let j = k + 2;
      while (j < lines.length && lines[j].trim().startsWith("|")) j++;
      out.push({ k: "table", head: cells(lines[k]), rows: lines.slice(k + 2, j).map(cells) });
      k = j;
      continue;
    }
    if (LIST_ITEM.test(line)) {
      flush();
      let j = k + 1;
      // 続くのは、箇条書きの行と字下げした続きの行
      while (j < lines.length && lines[j].trim() && (LIST_ITEM.test(lines[j]) || /^\s+\S/.test(lines[j]))) j++;
      for (const list of parseList(lines.slice(k, j))) out.push({ k: "list", list });
      k = j;
      continue;
    }
    para.push(line);
    k++;
  }
  flush();
}

/** 本文全体 → ブロックの列 */
export function parseMarkdown(text: string): Block[] {
  const out: Block[] = [];
  let pos = 0;
  for (const m of text.matchAll(FENCE)) {
    const at = m.index ?? 0;
    parseProse(text.slice(pos, at), out);
    const lang = m[1].trim();
    const code = m[2].replace(/\n$/, "");
    if (lang === "choices") {
      const opts = code
        .split("\n")
        .map((x) => x.trim())
        .filter(Boolean)
        .slice(0, MAX_CHOICES);
      if (opts.length) out.push({ k: "choices", opts });
    } else if (lang === "mermaid") out.push({ k: "mermaid", code });
    else out.push({ k: "code", lang, code });
    pos = at + m[0].length;
  }
  const rest = text.slice(pos);
  const open = OPEN_FENCE.exec(rest);
  if (!open) {
    parseProse(rest, out);
    return out;
  }
  // 閉じていない囲み: 後ろは全部コード（答えのボタンや図にはしない。続きが欠けているかもしれないので）
  parseProse(rest.slice(0, open.index), out);
  out.push({ k: "code", lang: open[1].trim(), code: rest.slice(open.index + open[0].length).replace(/\n$/, "") });
  return out;
}
