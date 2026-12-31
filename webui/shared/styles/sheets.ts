/** 読み込んだ CSS（build/styles.ts が登録する）を、描く場所のすべてに当てる。Shadow DOM でも普通の文書でも同じ方法で、CSP の style-src にも触れない。 */
const sheets: CSSStyleSheet[] = [];
const roots = new Set<Document | ShadowRoot>();

/** 後から読み込んだ部品の CSS も、すでに描いている場所に届く。 */
export function register(css: string): void {
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(css);
  sheets.push(sheet);
  for (const root of roots) root.adoptedStyleSheets.push(sheet);
}

export function adopt(root: Document | ShadowRoot): void {
  if (roots.has(root)) return;
  roots.add(root);
  root.adoptedStyleSheets.push(...sheets);
}

/** 文書から外した Shadow DOM を覚え続けないように。 */
export function release(root: ShadowRoot): void {
  roots.delete(root);
  root.adoptedStyleSheets = [];
}
