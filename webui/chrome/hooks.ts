import { useEffect, useState } from "react";
import { loadAsks, type Ask } from "../../runtime/chrome/extension/consent.js";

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

/** storage の names のどれかが変わるたびに run を呼ぶ。初めにも 1 回呼ぶ。run は変わらないものを渡す。 */
export function useStorage(names: string, run: () => void): void {
  useEffect(() => {
    const listed = names.split(" ");
    const changed = (changes: Record<string, unknown>) => listed.some((name) => name in changes) && run();
    chrome.storage.onChanged.addListener(changed);
    run();
    return () => chrome.storage.onChanged.removeListener(changed);
  }, [names, run]);
}

/** Chrome の権限が増えるか減るたびに run を呼ぶ。run は変わらないものを渡す。 */
export function usePermissions(run: () => void): void {
  useEffect(() => {
    const { onAdded, onRemoved } = chrome.permissions;
    for (const event of [onAdded, onRemoved]) event.addListener(run);
    return () => [onAdded, onRemoved].forEach((event) => event.removeListener(run));
  }, [run]);
}

/**
 * 本人に尋ねていること。changes は、確認のボタンの位置か意味が変わり得る変化の回数。
 * 番号と並びが同じでも、「読む」が「操作」に変わるとボタンが入れ替わり、上の接続や配信中の欄が伸び縮みすると下がずれるので、中身と接続と配信の状態の変化もすべて数える。
 */
export function useAsks() {
  const [found, setFound] = useState<{ asks: readonly Ask[]; changes: number }>({ asks: [], changes: 0 });
  const [read] = useState(() => async () => {
    const asks = (await loadAsks()).filter(({ kind, answer }) => answer !== "no" && (kind !== "stream" || !answer));
    setFound((before) => ({ asks, changes: before.changes + 1 }));
  });
  useStorage("asks casts mode state stopped", read);
  return found;
}
