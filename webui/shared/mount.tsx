import { StrictMode, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { adopt, release } from "./styles/sheets.ts";
import "./styles/base.css";

let count = 0;

/**
 * container の中に、共通の意匠で描く。Shadow DOM の中でも、普通のページの要素でも同じに見える。返す関数で外す。
 * 高さが決まっている container では、いっぱいに広がる。
 */
export function mount(container: ShadowRoot | HTMLElement, node: ReactNode): () => void {
  const root = container.getRootNode() as Document | ShadowRoot;
  adopt(root);
  const place = document.createElement("div");
  place.className = "root";
  container.append(place);
  // 1 つのページに何度も描くので、useId の値が重ならないようにする。
  const view = createRoot(place, { identifierPrefix: `s${count++}` });
  view.render(<StrictMode>{node}</StrictMode>);
  return () => {
    view.unmount();
    place.remove();
    if (root instanceof ShadowRoot) release(root);
  };
}
