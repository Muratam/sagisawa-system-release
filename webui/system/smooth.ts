/** 生成途中の文を、届いた分だけ溜めて、画面の更新ごとに少しずつ出す。新しく出た文字は、薄い状態から通常の濃さにする */
import { useLayoutEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import type { Block } from "../core/markdown.ts";
import { advance, Pace } from "./pace.ts";

/** 届いた文を出し切るまでの時間（ms）。次が届く前に出し切って止まらないように、経過を読む間隔（core/session.ts の STREAM_MS）より長くする */
const SPAN = 400;
/** 画面に戻ってから、離れていた間の文が届くのを待つ時間（ms） */
const BACK = 2000;

/** 新しく出た文字が、通常の濃さになるまでの時間（ms） */
const FADE = 180;
/** 薄い順の、濃さの段の名前（system.module.css の ::highlight）。名前はページ全体で 1 つの一覧に入る */
const SHADES = [1, 2, 3, 4, 5, 6].map((n) => `sagisawa-draft-${n}`);
/** 1 回描くのにかかる時間（ms。ならした値）がこれを超える間は、新しい文字も初めから通常の濃さで出す */
const HEAVY = 12;

/** この時刻までに届いた文は、溜めずに全部出す。Infinity は会話を開くまでと、画面を見ていない間 */
let whole = Infinity;

/** 会話を開いて見ているかを追う。開いたときと戻ったときに、すでにある文をすぐ全部出すため */
export function useWatching(box: React.RefObject<HTMLElement | null>, place: string, ready: boolean) {
  // 子の layout effect が先に走るので、会話を開いたときに一緒に描いた文は、ここで 0 にする前に全部出る
  useLayoutEffect(() => {
    const el = box.current;
    if (!el || !ready) return;
    let away = document.hidden || !el.clientHeight;
    whole = away ? Infinity : 0;
    const look = () => {
      const gone = document.hidden || !el.clientHeight;
      if (gone) whole = Infinity;
      else if (away) whole = performance.now() + BACK;
      away = gone;
    };
    const ro = new ResizeObserver(look);
    ro.observe(el);
    document.addEventListener("visibilitychange", look);
    return () => {
      ro.disconnect();
      document.removeEventListener("visibilitychange", look);
      whole = Infinity;
    };
  }, [box, place, ready]);
}

const lineAt = (text: string, at: number) => (at ? text.lastIndexOf("\n", at - 1) + 1 : 0);

/** old の at まで出していたとき、next ではどこまで出してあるとみなすか。別の文に替わったら 0、同じ文の書き換えなら同じ長さ */
export function carry(old: string, at: number, next: string): number {
  if (next.startsWith(old.slice(0, at))) return at;
  let same = 0;
  while (same < at && old[same] === next[same]) same++;
  if (same * 2 < at) return 0;
  const to = Math.min(at, next.length);
  return advance(next, lineAt(next, to), to);
}

const MARK = /^(?:[ \t]*(?:[-*+]|\d+[.)])[ \t]+|#{1,6}[ \t]+|```[^\n]*\n)/;
const CLOSE = /^```[ \t]*\n?$/;
const RULE = /^[ \t]*\|?[ \t]*:?-{2,}[ \t:|-]*\n?$/;
const SPANS = /(\*\*)([^*\n]+)(\*\*)|(`)([^`\n]+)(`)|(\[)([^\]\n]+)(\]\(https?:\/\/[^\s)]+\))/g;
const rowAt = (text: string, line: number) => {
  const end = text.indexOf("\n", line);
  return text.slice(line, end < 0 ? undefined : end + 1);
};

/**
 * at まで出すとき、実際に描くのは text の end までと close。書き方の記号（** や - など）が途中まで文字として見えて、後から消えないようにする。
 * line は at のある行の頭、code はその行がコードの囲みの中か
 */
export function reveal(text: string, at: number, line: number, code: boolean): { at: number; end: number; close: string } {
  const plain = { at, end: at, close: "" };
  const hide = { at, end: line, close: "" };
  if (at >= text.length) return plain;
  const row = rowAt(text, line);
  if (code) return CLOSE.test(row) && at < line + 3 ? hide : plain;
  const table = (x: string) => x.trimStart().startsWith("|");
  if (RULE.test(row) && line && table(rowAt(text, lineAt(text, line - 1)))) return { at: line + row.length, end: line + row.length, close: "" };
  if (at === line) return plain;
  if (table(row) && RULE.test(rowAt(text, line + row.length))) return hide;
  if (at < line + (MARK.exec(row)?.[0].length ?? 0)) return hide;
  for (const m of row.matchAll(SPANS)) {
    const [, open, inner, close] = m.filter((x) => x !== undefined);
    const from = line + m.index;
    const end = from + m[0].length;
    if (at <= from) break;
    if (at >= end) continue;
    const start = from + open.length;
    if (at <= start) return { at, end: from, close: "" };
    if (at >= start + inner.length) return { at: end, end, close: "" };
    // 太字の中のコードの途中なら、コードも閉じる
    const tick = open === "**" && text.slice(start, at).split("`").length % 2 === 0 && inner.includes("`", at - start);
    if (!tick) return { at, end: at, close };
    if (text[at - 1] !== "`") return { at, end: at, close: "`" + close };
    return at - 1 > start ? { at, end: at - 1, close } : { at, end: from, close: "" };
  }
  return plain;
}

/** もう変わらない所までのブロック。scan は見た行の終わり、done はブロックにした所、code は scan がコードの囲みの中か */
type Settled = { scan: number; done: number; code: boolean; blocks: readonly Block[] };
export const NONE: Settled = { scan: 0, done: 0, code: false, blocks: [] };

/** line（行の頭）までのうち、空行か囲みの終わりで切れる所までをブロックにする。ブロックは空行をまたがないので、分けて解釈しても同じになる */
export function settle(old: Settled, text: string, line: number, parse: (text: string) => Block[]): Settled {
  let { scan, done, code } = old;
  while (scan < line) {
    const next = text.indexOf("\n", scan) + 1;
    const row = text.slice(scan, next - 1);
    if (code) {
      if (CLOSE.test(row)) {
        code = false;
        done = next;
      }
    } else if (row.startsWith("```")) code = true;
    else if (!row.trim()) done = next;
    scan = next;
  }
  return { scan, done, code, blocks: done > old.done ? old.blocks.concat(parse(text.slice(old.done, done))) : old.blocks };
}

/** root の from 番目の子から後ろに描いた文字。コピーのボタンの文字は除く */
function textNodes(root: Element, from: number): Text[] {
  const out: Text[] = [];
  for (let el = root.children[from]; el; el = el.nextElementSibling!) {
    const walk = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    while (walk.nextNode()) if (!(walk.currentNode.parentNode instanceof HTMLButtonElement)) out.push(walk.currentNode as Text);
  }
  return out;
}
const joined = (nodes: readonly Text[]) => nodes.map((x) => x.data).join("");

/**
 * 新しく出た文字を薄くする。要素は足さず、文字の範囲に色を付ける（CSS Custom Highlight）ので、折り返し・選択・コピーと React の描いた要素は変わらない。
 * 使えないブラウザでは、初めから通常の濃さで出す
 */
function fader() {
  let live: { born: number; node: Text; from: number; to: number }[] = [];
  let shown: [Highlight, Range][] = [];
  const wipe = () => {
    for (const [h, range] of shown) h.delete(range);
    shown = [];
  };
  return {
    /** nodes のうち、前に出ていた old の続きを、新しい文字として覚える。続きでなければ（書き方が決まって形が変わったなど）、どれも通常の濃さにする */
    add(old: string, nodes: readonly Text[], now: number) {
      if (!joined(nodes).startsWith(old)) {
        live = [];
        return;
      }
      let at = 0;
      for (const node of nodes) {
        const from = Math.max(0, old.length - at);
        if (from < node.length) live.push({ born: now, node, from, to: node.length });
        at += node.length;
      }
    },
    /** 薄い文字が残っているか */
    busy: () => live.length > 0,
    /** 今の濃さにする。何か変えたら true */
    paint(now: number): boolean {
      if (!live.length && !shown.length) return false;
      wipe();
      live = live.filter((x) => now - x.born < FADE && x.node.isConnected && x.to <= x.node.length);
      for (const x of live) {
        const name = SHADES[Math.max(0, Math.floor(((now - x.born) / FADE) * SHADES.length))];
        const h = CSS.highlights.get(name) ?? new Highlight();
        CSS.highlights.set(name, h);
        const range = new Range();
        range.setStart(x.node, x.from);
        range.setEnd(x.node, x.to);
        h.add(range);
        shown.push([h, range]);
      }
      return true;
    },
    clear() {
      live = [];
      wipe();
    },
  };
}

/** 生成途中の文の、いま出す分。root はそのブロックを順に子に持つ要素。変わらないブロックは前と同じ参照にする */
export function useSmooth(text: string, parse: (text: string) => Block[], root: React.RefObject<HTMLElement | null>): readonly Block[] {
  const [blocks, setBlocks] = useState<readonly Block[]>([]);
  const [fade] = useState(fader);
  useLayoutEffect(() => fade.clear, [fade]);
  // at は出した所。rest の時刻までは描かない。cost は 1 回描くのにかかる時間をならしたもの
  const run = useRef({ text: "", at: 0, rest: 0, cost: 0, settled: NONE });
  const [pace] = useState(() => new Pace(SPAN));
  useLayoutEffect(() => {
    const r = run.current;
    const draw = () => {
      const line = lineAt(text, r.at);
      r.settled = settle(r.settled, text, line, parse);
      const x = reveal(text, r.at, line, r.settled.code);
      r.at = x.at;
      pace.reach(x.at);
      setBlocks(r.settled.blocks.concat(parse(text.slice(r.settled.done, x.end) + x.close)));
    };
    let frame = 0;
    const step = (now: number) => {
      if (now >= r.rest) {
        const to = Math.floor(pace.go(now));
        const from = performance.now();
        const next = advance(text, r.at, to);
        const grow = next !== r.at;
        if (grow) {
          r.at = next;
          // 画面に戻った直後は、離れる前に届いていた残りも、初めから通常の濃さで出す
          const el = now >= whole && r.cost <= HEAVY && typeof Highlight !== "undefined" ? root.current : null;
          // 確定したブロックは描き直さないので、その後ろだけを前後で比べる
          const kept = r.settled.blocks.length;
          const old = el ? joined(textNodes(el, kept)) : "";
          flushSync(draw);
          if (el) fade.add(old, textNodes(el, kept), now);
        }
        const faded = fade.paint(now);
        // 描く重さ（計算・配置・塗り）と同じ時間は描かずに空ける。長い文や遅い端末では、描く回数が減ってまとめて出る。次のタスクは、この回の配置と塗りの後に動く
        if (grow || faded)
          setTimeout(() => {
            const to = performance.now();
            r.rest = to + (to - from);
            if (grow) r.cost += (to - from - r.cost) / 5;
          });
      }
      if (r.at < text.length || fade.busy()) frame = requestAnimationFrame(step);
    };
    const now = performance.now();
    const all = now < whole;
    if (whole !== Infinity) whole = 0;
    pace.go(now);
    const grown = !all && text.startsWith(r.text.slice(0, r.at));
    if (!grown) r.at = all ? text.length : carry(r.text, r.at, text);
    if (!text.startsWith(r.text.slice(0, r.settled.scan))) r.settled = NONE;
    r.text = text;
    pace.feed(text.length, grown ? undefined : r.at);
    if (!grown) {
      fade.clear();
      draw();
    }
    // 出し切っていても、薄い文字が残っていれば続ける
    frame = requestAnimationFrame(step);
    return () => cancelAnimationFrame(frame);
  }, [text, parse, root, fade, pace]);
  return blocks;
}
