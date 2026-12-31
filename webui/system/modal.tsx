/** 全画面で開く <dialog>。最前面に出す・後ろを押せなくする・Esc で閉じるのは showModal に任せる */
import { useEffect, useRef, type RefObject } from "react";
import { focusIn } from "./dom.ts";

/** 描いている間 dialog を開く。閉じたら onClose を呼び、開く前にフォーカスのあった所へ戻す */
export function useModal(ref: RefObject<HTMLDialogElement | null>, onClose: () => void) {
  const latest = useRef(onClose);
  useEffect(() => {
    latest.current = onClose;
  });
  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    const opener = focusIn(dialog);
    const closed = () => {
      // 知らせは後から届く。閉じてすぐ開き直したとき（React の StrictMode）の、前の回のものは無視する
      if (!dialog.open) latest.current();
    };
    dialog.addEventListener("close", closed);
    dialog.showModal();
    return () => {
      dialog.removeEventListener("close", closed);
      dialog.close();
      if (opener?.isConnected && focusIn(opener) !== opener) opener.focus({ preventScroll: true });
    };
  }, [ref]);
}

/** 画像の拡大。どこを押しても閉じる。親は url がある間だけ描く */
export function ZoomDialog({ url, onClose, className, closeClassName }: { url: string; onClose: () => void; className: string; closeClassName: string }) {
  const ref = useRef<HTMLDialogElement>(null);
  useModal(ref, onClose);
  return (
    <dialog ref={ref} className={className} aria-label="大きく見る" onClick={() => ref.current?.close()}>
      <img src={url} alt="" />
      <button type="button" className={closeClassName}>
        閉じる
      </button>
    </dialog>
  );
}
