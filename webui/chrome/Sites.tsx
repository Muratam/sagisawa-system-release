import { useEffect, useState } from "react";
import type { Level } from "../../runtime/chrome/extension/consent.js";
import { assign, lacking, permit, welcome } from "../../runtime/chrome/extension/permits.js";
import { Button } from "../shared/components/Button.tsx";
import { Select } from "../shared/components/Select.tsx";
import { useStorage } from "./hooks.ts";
import { text } from "./text.ts";
import s from "./popup.module.css";

type Newcomer = "ask" | "read" | "operate";
type Row = { name: string; level: Level; missing: boolean };

const choices = <Id extends Level | Newcomer>(...levels: Id[]) => levels.map((id) => ({ id, name: text(`level_${id}`) }));
const LEVELS = choices("deny", "read", "operate");
const NEWCOMER = choices("ask", "read", "operate");

async function look() {
  const { sites, newcomer } = await chrome.storage.local.get<{ sites: Record<string, Level>; newcomer: Newcomer }>({ sites: {}, newcomer: "ask" });
  const rows = await Promise.all(Object.entries(sites).sort().map(async ([name, level]): Promise<Row> => ({ name, level, missing: await lacking(name, level) })));
  return { rows, newcomer };
}

/** サイトごとの許可 */
export function Sites() {
  const [found, setFound] = useState<Awaited<ReturnType<typeof look>> | null>(null);
  const [read] = useState(() => async () => setFound(await look()));
  useStorage("sites newcomer", read);
  useEffect(() => {
    const { onAdded, onRemoved } = chrome.permissions;
    for (const event of [onAdded, onRemoved]) event.addListener(read);
    return () => [onAdded, onRemoved].forEach((event) => event.removeListener(read));
  }, [read]);
  if (!found) return null;
  return (
    <>
      <p className={s.note}>{text("sites_note")}</p>
      <Select label={text("newcomer")} options={NEWCOMER} value={found.newcomer} onChange={welcome} />
      <ul className={s.sites}>
        {found.rows.map(({ name, level, missing }) => (
          <li key={name}>
            <span className={s.site}>{name}{missing ? <span className={s.missing}>{text("ungranted")}</span> : null}</span>
            <Select bare label={name} options={LEVELS} value={level} onChange={(next) => permit(name, next)} />
            <Button small kind="quiet" onClick={() => assign(name, null)}>{text("forget")}</Button>
          </li>
        ))}
      </ul>
      <p className={s.note}>{text("operate_note")}</p>
    </>
  );
}
