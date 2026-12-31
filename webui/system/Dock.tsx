import { createContext, useContext } from "react";
import { createPortal } from "react-dom";
import s from "./system.module.css";

/** 会話の表示の下の、入力欄を置く場所（System.tsx の Room）。重ねる欄がこの上で止まるように、会話の表示の外にある */
export const DockSlot = createContext<HTMLElement | null>(null);

/** 下の入力欄。inside なら会話の表示の中に置く（チャット。重ねる欄は入力欄の上にもかかる） */
export function Dock({ inside = false, children }: { inside?: boolean; children: React.ReactNode }) {
  const slot = useContext(DockSlot);
  const dock = <div className={s.dock}>{children}</div>;
  if (inside) return dock;
  return slot ? createPortal(dock, slot) : null;
}
