/** Shadow DOM の中で働く DOM の処理。document からは、中の要素・フォーカス・スクロールが見えない */

/** el のある木（Shadow DOM の中なら、その根） */
export const rootOf = (el: Element): Document | ShadowRoot => el.getRootNode() as Document | ShadowRoot;

/** 同じ木の中で、フォーカスのある要素 */
export function focusIn(el: Element): HTMLElement | null {
  const { activeElement } = rootOf(el);
  return activeElement instanceof HTMLElement ? activeElement : null;
}

/** 起きた場所の要素。document で受けると、Shadow DOM の中で起きたことは、置いた要素で起きたように見える */
export const originOf = (e: Event): Node | null => {
  const [at] = e.composedPath();
  return at instanceof Node ? at : null;
};

/** el を動かし得るスクロールの全部で run を呼ぶ。中のスクロールは Shadow DOM の外に伝わらないので、木の根でも受ける。返す関数でやめる */
export function onScroll(el: Element, run: (e: Event) => void): () => void {
  const roots = new Set<Document | ShadowRoot>([document, rootOf(el)]);
  for (const root of roots) root.addEventListener("scroll", run, { capture: true, passive: true });
  return () => {
    for (const root of roots) root.removeEventListener("scroll", run, { capture: true });
  };
}
