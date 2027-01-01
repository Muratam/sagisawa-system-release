import { useEffect, useState } from "react";

const PAUSE = 700;

/** 並びやボタンが変わった直後か。読んでいないものを押し間違えないように、その間は許可などを押せなくする。key は見た目を決める値をつないだもの。 */
export function useHeld(key: string): boolean {
  const [settled, setSettled] = useState<string | null>(null);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(key), PAUSE);
    return () => clearTimeout(timer);
  }, [key]);
  return settled !== key; // 変わった画面と同じ描画で、押せなくなる。
}
