import { useEffect, useState } from "react";
import { loadAsks, type StreamAsk } from "../../runtime/chrome/extension/consent.js";
import { missingOf, readPermits, type Missing } from "../../runtime/chrome/extension/permits.js";
import { readStatus, type Status } from "../../runtime/chrome/extension/status.js";

const PAUSE = 700;

/** 画面が変わった直後か。押す直前に並びやボタンが変わって、読んでいないものを許可しないように、その間は押せなくする。count は変わるたびに増える数。 */
export function useHeld(count: number): boolean {
  const [settled, setSettled] = useState(-1);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(count), PAUSE);
    return () => clearTimeout(timer);
  }, [count]);
  return settled !== count; // 変わった画面と同じ描画で、押せなくなる。
}

type Now = { status: Status; streams: readonly StreamAsk[]; missing: readonly Missing[] };

async function look(): Promise<Now> {
  const [status, asks, permits] = await Promise.all([readStatus(), loadAsks(), readPermits()]);
  return { status, streams: asks.filter((ask): ask is StreamAsk => ask.kind === "stream" && !ask.answer), missing: missingOf(permits) };
}

/** 画面に出すものの全部。changes は、出すものが変わった回数。 */
export function useNow() {
  const [found, setFound] = useState<{ now: Now | null; changes: number }>({ now: null, changes: 0 });
  useEffect(() => {
    const read = async () => {
      const now = await look();
      setFound((before) => (JSON.stringify(before.now) === JSON.stringify(now) ? before : { now, changes: before.changes + 1 }));
    };
    const events = [chrome.storage.onChanged, chrome.permissions.onAdded, chrome.permissions.onRemoved];
    for (const event of events) event.addListener(read);
    read();
    return () => events.forEach((event) => event.removeListener(read));
  }, []);
  return found;
}
