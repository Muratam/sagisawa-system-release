/** 貼り付けとドロップで、入力欄に添えるファイル */
import { useEffect, useState } from "react";

/** 貼り付けで添えるファイルの形（ClipboardEvent の一部） */
type PasteLike = {
  defaultPrevented: boolean;
  clipboardData: { getData(type: string): string; items: ArrayLike<{ kind: string; getAsFile(): File | null }> } | null;
};

/**
 * 貼り付けで入力欄に添えるファイル（空なら添えない）。クリップボードに文があれば普通の貼り付け。
 * ほかの所がもう扱った貼り付け（defaultPrevented）は添えない
 */
function pasteFiles(e: PasteLike): File[] {
  const cd = e.clipboardData;
  if (e.defaultPrevented || !cd || cd.getData("text/plain")) return [];
  return Array.from(cd.items)
    .filter((x) => x.kind === "file")
    .map((x) => x.getAsFile())
    .filter((f): f is File => !!f);
}

/**
 * 貼り付け（pasteFiles）とドロップ（会話の画面のどこでも。ファイルを落としてもページは移らない）。会話の画面だけ。どちらの出来事も Shadow DOM の外まで伝わるので、document で受ける
 */
export function usePasteDrop(on: boolean, add: (files: File[]) => void): boolean {
  const [dropping, setDropping] = useState(false);
  useEffect(() => {
    if (!on) return;
    let depth = 0;
    const hasFiles = (e: DragEvent) => !!e.dataTransfer && [...e.dataTransfer.types].includes("Files");
    const onPaste = (e: ClipboardEvent) => {
      const files = pasteFiles(e);
      if (!files.length) return;
      e.preventDefault();
      add(files);
    };
    const onEnter = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      depth++;
      setDropping(true);
    };
    const onLeave = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      depth = Math.max(0, depth - 1);
      if (!depth) setDropping(false);
    };
    const onOver = (e: DragEvent) => {
      if (hasFiles(e)) e.preventDefault();
    };
    const onDrop = (e: DragEvent) => {
      depth = 0;
      setDropping(false);
      if (!hasFiles(e)) return;
      e.preventDefault();
      add([...(e.dataTransfer?.files ?? [])]);
    };
    document.addEventListener("paste", onPaste);
    document.addEventListener("dragenter", onEnter);
    document.addEventListener("dragleave", onLeave);
    document.addEventListener("dragover", onOver);
    document.addEventListener("drop", onDrop);
    return () => {
      setDropping(false);
      document.removeEventListener("paste", onPaste);
      document.removeEventListener("dragenter", onEnter);
      document.removeEventListener("dragleave", onLeave);
      document.removeEventListener("dragover", onOver);
      document.removeEventListener("drop", onDrop);
    };
  }, [on, add]);
  return dropping;
}
