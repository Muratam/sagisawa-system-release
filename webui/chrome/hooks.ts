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

/**
 * 本人に尋ねていること。changes は、確認のボタンの位置か意味が変わり得る変化の回数。
 * 番号と並びが同じでも、「読む」が「操作」に変わるとボタンが入れ替わり、上の接続の欄が伸び縮みすると全体がずれるので、中身と接続の状態の変化もすべて数える。
 */
export function useAsks() {
  const [found, setFound] = useState<{ asks: readonly Ask[]; changes: number }>({ asks: [], changes: 0 });
  const [read] = useState(() => async () => {
    const asks = (await loadAsks()).filter(({ answer }) => answer !== "no");
    setFound((before) => ({ asks, changes: before.changes + 1 }));
  });
  useStorage("asks mode state stopped", read);
  return found;
}
