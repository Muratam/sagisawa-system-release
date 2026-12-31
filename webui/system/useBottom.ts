import { useCallback, useLayoutEffect, useRef } from "react";
import { useWatching } from "./smooth.ts";

/** 一番下に近いとみなす距離（px） */
const NEAR = 120;
/** 離れた会話で読んでいた場所（一番下なら置かない）。row は発言の番号、top は見えている場所の上端からの位置 */
const places = new Map<string, { row: string; top: number }>();

/**
 * 一番下に近い間は、中身や枠の大きさが変わっても一番下を保つ。上を読んでいる間は、見えている行の位置を保つ（上の経過を後から読んでも、読んでいる文が動かない）。
 * place があれば、離れて戻ったときに読んでいた場所へ戻す（ready は中身を描いたか）。showTop は渡した要素の頭を見せ、もう一度下へ送るまで一番下を追わない
 */
export function useBottom(place = "", ready = true) {
  const box = useRef<HTMLDivElement>(null);
  const log = useRef<HTMLDivElement>(null);
  const near = useRef(true);
  const held = useRef<{ el: Element; top: number } | null>(null);
  useWatching(box, place, ready);
  const hold = useCallback(() => {
    const el = box.current;
    if (!el || !log.current) return;
    // 隠れている間の値では決めない
    if (!el.clientHeight) return;
    near.current = el.scrollHeight - el.scrollTop - el.clientHeight < NEAR;
    const edge = el.getBoundingClientRect().top;
    const row = near.current ? undefined : [...log.current.querySelectorAll("[data-message]")].find((x) => x.getBoundingClientRect().bottom > edge);
    const part = row && ([...row.children].find((x) => !(x instanceof HTMLElement && x.dataset.gate !== undefined) && x.getBoundingClientRect().bottom > edge) ?? row);
    held.current = part ? { el: part, top: part.getBoundingClientRect().top - edge } : null;
    if (!place) return;
    const top = row ? row.getBoundingClientRect().top - edge : 0;
    // 起動時の指示文は戻ると閉じているので、途中を読んでいても行の頭に戻す
    if (row) places.set(place, { row: row.getAttribute("data-message") ?? "", top: row.getAttribute("data-message") === "prompt" ? Math.max(top, 0) : top });
    else places.delete(place);
  }, [place]);
  useLayoutEffect(() => {
    const el = box.current;
    if (!el || !log.current) return;
    const ro = new ResizeObserver(() => {
      if (!el.clientHeight) return;
      const x = held.current;
      if (near.current) el.scrollTop = el.scrollHeight;
      else if (x?.el.isConnected) el.scrollTop += x.el.getBoundingClientRect().top - el.getBoundingClientRect().top - x.top;
    });
    ro.observe(el);
    ro.observe(log.current);
    el.addEventListener("scroll", hold, { passive: true });
    return () => {
      ro.disconnect();
      el.removeEventListener("scroll", hold);
    };
  }, [hold]);
  // 部品を作り直さずに別の会話へ替わったら、前の会話で読んでいた位置を引き継がず、一番下から始める
  useLayoutEffect(() => {
    near.current = true;
    held.current = null;
  }, [place]);
  useLayoutEffect(() => {
    const was = places.get(place);
    const row = ready && was ? log.current?.querySelector(`[data-message="${was.row}"]`) : null;
    if (!row || !was || !box.current) return;
    near.current = false;
    box.current.scrollTop += row.getBoundingClientRect().top - box.current.getBoundingClientRect().top - was.top;
    held.current = { el: row, top: was.top };
  }, [place, ready]);
  const showTop = useCallback((el: HTMLElement) => {
    if (!box.current) return;
    near.current = false;
    box.current.scrollTop += el.getBoundingClientRect().top - box.current.getBoundingClientRect().top;
    held.current = { el, top: 0 };
  }, []);
  /** el を今の位置に留める。一番下にいても、開いた中身の分だけ上へ流れないようにする */
  const stay = useCallback((el: HTMLElement) => {
    if (!box.current) return;
    near.current = false;
    held.current = { el, top: el.getBoundingClientRect().top - box.current.getBoundingClientRect().top };
  }, []);
  return { box, log, showTop, stay, hold };
}

/** 新しく届いた吹き出し（[data-bubble]）を、薄い状態から出す。まとめて届いたときと、前の吹き出しが置き換わっただけのときは動かさない */
export function useEnter(log: React.RefObject<HTMLElement | null>, ready: boolean) {
  useLayoutEffect(() => {
    const el = log.current;
    if (!el || !ready || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const bubbles = (list: NodeList) => [...list].flatMap((x) => (x instanceof HTMLElement ? (x.matches("[data-bubble]") ? [x] : [...x.querySelectorAll<HTMLElement>("[data-bubble]")]) : []));
    const mo = new MutationObserver((all) => {
      const added = all.flatMap((m) => bubbles(m.addedNodes));
      if (!added.length || added.length > 3 || all.some((m) => bubbles(m.removedNodes).length)) return;
      const last = [...el.querySelectorAll("[data-message]")].at(-1);
      for (const x of added) if (!x.closest("[data-message]") || last?.contains(x)) x.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 200, easing: "cubic-bezier(0.2, 0.8, 0.2, 1)" });
    });
    mo.observe(el, { childList: true, subtree: true });
    return () => mo.disconnect();
  }, [log, ready]);
}
