import { useState } from "react";
import { Button } from "../shared/components/Button.tsx";
import { useStorage } from "./hooks.ts";
import { clock, text } from "./text.ts";
import s from "./popup.module.css";

/** 本体の stream.js が書く控えのうち、ここで使うもの */
type Saved = { casts: Record<string, { tab: number; status: string }>; stream: { wants: Record<string, { want: { sources: { key: string; seen_at?: string | null }[] } }> } };
type Row = { id: number; title: string; seen: string };

const LIVE = ["starting", "running", "disconnected"];

async function look(): Promise<Row[]> {
  const { casts, stream } = await chrome.storage.session.get<Saved>({ casts: {}, stream: { wants: {} } });
  const live = Object.entries(casts).filter(([, { status }]) => LIVE.includes(status));
  const sources = Object.values(stream.wants).flatMap(({ want }) => want.sources);
  const rows = [...new Set(live.map(([, { tab }]) => tab))].map(async (id): Promise<Row | null> => {
    const keys = live.filter(([, { tab }]) => tab === id).map(([key]) => key); // 同じタブを、複数のホストへ送ることがある。
    const seen = sources.filter(({ key }) => keys.includes(key)).map(({ seen_at }) => seen_at ?? "").sort().at(-1) ?? "";
    const tab = await chrome.tabs.get(id).catch(() => null);
    return tab && { id, title: tab.title ?? "", seen };
  });
  return (await Promise.all(rows)).filter((row) => row !== null);
}

/** 配信中のタブ。「止める」は本体の stream.js が受け取り、許可も取り消す。 */
export function Casts() {
  const [rows, setRows] = useState<readonly Row[]>([]);
  const [read] = useState(() => async () => setRows(await look()));
  useStorage("casts stream", read);
  if (!rows.length) return null;
  return (
    <section className={s.casts}>
      <h2 className={s.name}>{text("casts")}</h2>
      <p className={s.note}>{text("cast_note")}</p>
      <ul className={s.sites}>
        {rows.map(({ id, title, seen }) => (
          <li key={id}>
            <span className={s.site}>{title}<span className={s.seen}>{seen ? text("cast_seen", clock(seen)) : text("cast_unseen")}</span></span>
            <Button small onClick={() => void chrome.runtime.sendMessage({ uncast: id })}>{text("cast_stop")}</Button>
          </li>
        ))}
      </ul>
    </section>
  );
}
