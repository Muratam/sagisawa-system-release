import type { Missing } from "../../runtime/chrome/extension/permits.js";
import { grant } from "../../runtime/chrome/extension/permits.js";
import { Button } from "../shared/components/Button.tsx";
import { text } from "./text.ts";
import s from "./popup.module.css";

const nameOf = (each: Missing) => (each.kind === "site" ? each.site : text(`missing_${each.kind}`));

/** 許可したのに足りない、Chrome 自体の権限。Chrome は、この画面のボタンを押したときにしか求めさせない。 */
export function Grants({ missing }: { missing: readonly Missing[] }) {
  if (!missing.length) return null;
  return (
    <section className={s.section}>
      <p className={s.warn}>{text("ungranted", missing.map(nameOf).join("・"))}</p>
      <Button onClick={() => void grant(missing).catch(() => {})}>{text("grant")}</Button>
    </section>
  );
}
