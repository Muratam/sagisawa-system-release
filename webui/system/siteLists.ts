/** サイトごとの許可を、段階ごとの一覧としてまとめて編集するときの判定。画面は PcSites.tsx */
import { siteNamed } from "../../runtime/chrome/extension/consent.js";
import type { PcLevel, PcPermit } from "../core/api.ts";

/** 1 サイトの変更。null は未設定 */
export type Step = { site: string; from: PcLevel | null; to: PcLevel | null };
/** steps は適用する変更。joined と left は、編集を始めた後に、ほかの画面や拡張でこの一覧に入ったものと外れたもの（どちらもそのまま残す） */
export type Plan = { steps: readonly Step[]; joined: readonly string[]; left: readonly string[] };

const bare = (site: string): string => site.replace(/^http:\/\//, "");
/** サイト名の順。http:// は無視する */
export const bySite = ({ site: a = "" }: PcPermit, { site: b = "" }: PcPermit): number => (bare(a) < bare(b) ? -1 : bare(a) > bare(b) ? 1 : a.length - b.length);
/** その段階のサイトの全部 */
export const namesOf = (items: readonly PcPermit[], level: PcLevel): string[] => items.filter((x) => x.level === level).sort(bySite).map((x) => x.site ?? "");
/** 1 行 1 サイト。続けて貼れるように、改行で終える */
export const textOf = (names: readonly string[]): string => names.map((x) => `${x}\n`).join("");

/** 拡張は受け付けるが、どのページとも一致しない名前（*.example.com、a.com,b.com、空白が %20 になったもの）。効かない「拒否」を登録させない */
const NEVER = /[*,%]/;
/** 空行と重複は除く。bad はサイトとして読めない行（line は 1 から） */
export function parseSites(text: string): { names: string[]; bad: { line: number; text: string }[] } {
  const names = new Set<string>();
  const bad: { line: number; text: string }[] = [];
  text.split(/\r?\n/).forEach((row, i) => {
    const given = row.trim();
    if (!given) return;
    const site = siteNamed(given);
    if (site && !NEVER.test(site)) names.add(site);
    else bad.push({ line: i + 1, text: given });
  });
  return { names: [...names], bad };
}

export const levelsOf = (items: readonly PcPermit[]): ReadonlyMap<string, PcLevel> => new Map(items.map((x) => [x.site ?? "", x.level]));

/** 編集を始めたときの一覧（base）と編集した一覧（names）の違いを、今の許可（items）に当てる。済んだ変更は steps に出ないので、途中で止まった後も、残りはこれで分かる */
export function planOf(base: readonly string[], names: readonly string[], items: readonly PcPermit[], level: PcLevel): Plan {
  const [was, want, now] = [new Set(base), new Set(names), levelsOf(items)];
  return {
    steps: [
      ...names.filter((x) => !was.has(x) && now.get(x) !== level).map((site) => ({ site, from: now.get(site) ?? null, to: level })),
      ...base.filter((x) => !want.has(x) && now.get(x) === level).map((site) => ({ site, from: level, to: null })),
    ],
    joined: namesOf(items, level).filter((x) => !was.has(x) && !want.has(x)),
    left: base.filter((x) => want.has(x) && now.get(x) !== level),
  };
}
