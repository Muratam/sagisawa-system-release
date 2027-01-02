import { useEffect, useState } from "react";
import { loadAsks, type StreamAsk } from "../../runtime/chrome/extension/consent.js";
import { readInstruction, type Instruction } from "../../runtime/chrome/extension/instruction.js";
import { missingOf, readPermits, type Missing } from "../../runtime/chrome/extension/permits.js";
import { readStatus, type Status } from "../../runtime/chrome/extension/status.js";
import { lookAsks, type Seen } from "./desk.ts";

type Now = { status: Status; streams: readonly StreamAsk[]; unread: boolean; missing: readonly Missing[]; instruction: { tab: number; found: Instruction } | null; seen: Seen };

type Cast = { tab: number; status: string; block: string; target: string | null };

/** 今見ているタブの、操作の説明 */
async function lookInstruction() {
  const [{ id: tab }] = await chrome.tabs.query({ active: true, currentWindow: true });
  const found = await readInstruction(tab!);
  return found && { tab: tab!, found };
}

/** 今見ているタブが、読取の許可がないので配信できていないか。許可を尋ねている間（target がある）は、確認待ちに出ているので含めない。casts は拡張の stream.js が書く */
async function lookUnread() {
  const [[{ id }], { casts }] = await Promise.all([chrome.tabs.query({ active: true, currentWindow: true }), chrome.storage.session.get<{ casts: Record<string, Cast> }>({ casts: {} })]);
  return Object.values(casts).some(({ tab, status, block, target }) => tab === id && ["running", "waiting"].includes(status) && !target && ["permission", "declined"].includes(block));
}

async function look(): Promise<Now> {
  const [status, asks, unread, permits, instruction, seen] = await Promise.all([readStatus(), loadAsks(), lookUnread(), readPermits(), lookInstruction(), lookAsks()]);
  return { status, unread, streams: asks.filter((ask): ask is StreamAsk => ask.kind === "stream" && !ask.answer), missing: missingOf(permits), instruction, seen };
}

/** 画面に出すものの全部 */
export function useNow() {
  const [found, setFound] = useState<Now | null>(null);
  useEffect(() => {
    let count = 0;
    let expiry: ReturnType<typeof setTimeout>;
    const read = async () => {
      const turn = ++count;
      const now = await look();
      if (turn !== count) return; // 後から読み始めた方を使う。
      clearTimeout(expiry);
      const next = Math.min(...now.seen.asks.map(({ until }) => until ?? Infinity));
      if (next < Infinity) expiry = setTimeout(read, next - Date.now() + 100); // 1 回だけの許可の期限
      setFound((before) => (JSON.stringify(before) === JSON.stringify(now) ? before : now));
    };
    const events = [chrome.storage.onChanged, chrome.permissions.onAdded, chrome.permissions.onRemoved, chrome.tabs.onActivated];
    const moved = (_: number, { url }: { url?: string }) => void (url && read()); // 題名などの変化では、確認のボタンを止めない。
    chrome.tabs.onUpdated.addListener(moved);
    for (const event of events) event.addListener(read);
    read();
    return () => {
      count = Infinity;
      clearTimeout(expiry);
      events.forEach((event) => event.removeListener(read));
      chrome.tabs.onUpdated.removeListener(moved);
    };
  }, []);
  return found;
}
