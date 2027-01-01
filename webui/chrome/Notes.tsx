import type { Status } from "../../runtime/chrome/extension/status.js";
import { lookup, text } from "./text.ts";
import s from "./popup.module.css";

/** 状態の説明と、対処が要るときの案内。状態の印・接続先・「接続」か「停止」は、本体の popup.html と popup.js にある。 */
export function Notes({ status: { now, detail, outdated, waiting } }: { status: Status }) {
  const note = [lookup(`help_${now}`), detail].filter(Boolean).join(" ");
  if (!note && !outdated && !waiting) return null;
  return (
    <section className={s.section}>
      {note ? <p className={s.note}>{note}</p> : null}
      {outdated ? <p className={s.warn}>{text("outdated")}</p> : null}
      {waiting ? <p className={s.warn}>{text("waiting", String(waiting))}</p> : null}
    </section>
  );
}
