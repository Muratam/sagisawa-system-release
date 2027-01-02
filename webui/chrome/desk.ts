/** 本体の manage.js の DESK とのやり取り */
import { siteOf } from "../../runtime/chrome/extension/consent.js";
import type { PcAnswer, PcAsk, PcContent } from "../core/api.ts";

export async function ask<T>(desk: string, given: object = {}): Promise<T> {
  const reply: { result: T } | { error: string } | undefined = await chrome.runtime.sendMessage({ desk, ...given });
  if (!reply || "error" in reply) throw new Error(reply?.error);
  return reply.result;
}

/** 確認 1 件。本体の review.js の show の形に、対象のタブの題名（title）を足したもの。place はタブに結び付かなければ null */
export type Ask = Pick<PcAsk, "id" | "revision" | "needs" | "answer"> & {
  who: string;
  site: string;
  inside: string[];
  until: number | null;
  choices: PcAnswer[];
  content: (Omit<PcContent, "omitted_count"> & { omitted: number }) | null;
  requests: string[];
  place: number | null;
  title: string;
};
/** 確認と、今見ているタブ。今のタブの分を先に並べる */
export type Seen = { asks: Ask[]; tab: number; site: string };

export async function lookAsks(): Promise<Seen> {
  const [found, [{ id, url = "" }]] = await Promise.all([ask<Ask[]>("asks").catch(() => []), chrome.tabs.query({ active: true, currentWindow: true })]);
  const asks = await Promise.all(found.map(async (each) => ({ ...each, title: each.place === null ? "" : ((await chrome.tabs.get(each.place).catch(() => null))?.title ?? "") })));
  const here = ({ place }: Ask) => place === id;
  return { asks: [...asks.filter(here), ...asks.filter((each) => !here(each))], tab: id!, site: siteOf(url) };
}
