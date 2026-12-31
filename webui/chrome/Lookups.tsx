import { useState } from "react";
import { readLookups } from "../../runtime/chrome/extension/consent.js";
import { chooseLookup } from "../../runtime/chrome/extension/permits.js";
import { Button } from "../shared/components/Button.tsx";
import { Select } from "../shared/components/Select.tsx";
import { usePermissions, useStorage } from "./hooks.ts";
import { text } from "./text.ts";
import s from "./popup.module.css";

const LOOKUPS = ["tabs", "history"] as const;
const CHOICES = (["deny", "ask", "always"] as const).map((id) => ({ id, name: text(`choice_${id}`) }));

/** 全タブ一覧と閲覧履歴の取得の許可 */
export function Lookups() {
  const [found, setFound] = useState<Awaited<ReturnType<typeof readLookups>> | null>(null);
  const [read] = useState(() => async () => setFound(await readLookups()));
  useStorage("lookups", read);
  usePermissions(read);
  if (!found) return null;
  return (
    <section className={s.lookups}>
      <h2 className={s.name}>{text("lookups")}</h2>
      {LOOKUPS.map((name) => (
        <div key={name}>
          <Select label={text(`lookups_${name}`)} options={CHOICES} value={found[name].choice} onChange={(choice) => chooseLookup(name, choice)} />
          {found[name].choice !== "deny" && !found[name].granted ? (
            // Chrome の確認を閉じたときなど。同じものを選び直しても、変わったことにならない。
            <div className={s.line}>
              <span className={s.missing}>{text("ungranted")}</span>
              <Button small onClick={() => chooseLookup(name, found[name].choice)}>{text("grant")}</Button>
            </div>
          ) : null}
        </div>
      ))}
      <p className={s.note}>{text("lookups_note")}</p>
    </section>
  );
}
