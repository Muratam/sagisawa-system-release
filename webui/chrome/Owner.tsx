import { useCallback, useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { siteOf } from "../../runtime/chrome/extension/consent.js";
import { PC_USER, type PcReceiver } from "../core/api.ts";
import { FREE_WORD, receiverOptions, whoWord } from "../system/pcTexts.ts";
import { ask } from "./desk.ts";
import { text } from "./text.ts";
import s from "./popup.module.css";

/** 今のタブの担当。ready が偽なら変えられず、担当は名前（who）だけが分かる */
type Held = { ready: boolean; who: string; holder: PcReceiver | null };
type Seen = Held & { tab: number; site: string };
type Receivers = { items: PcReceiver[]; unavailable_hosts: string[] };

/** 今見ているタブの担当。サイトのないページなら null */
function useSeen() {
  const [seen, setSeen] = useState<Seen | null>(null);
  useEffect(() => {
    let count = 0;
    const read = async () => {
      const turn = ++count;
      const [{ id, url = "" }] = await chrome.tabs.query({ active: true, currentWindow: true });
      const [tab, site] = [id!, siteOf(url)];
      setSeen((before) => (before?.tab === tab && before.site === site ? before : null)); // 前のタブのために開いていた一覧を閉じる。
      const held = site ? await ask<Held>("holder", { tab }).catch((): Held => ({ ready: false, who: "", holder: null })) : null;
      if (turn === count) setSeen(held && { ...held, tab, site });
    };
    const stored = (changes: object) => void (Object.keys(changes).some((name) => name === "manage" || name.startsWith("owner:")) && read());
    const moved = (_: number, { url }: { url?: string }) => void (url && read());
    chrome.storage.session.onChanged.addListener(stored);
    chrome.tabs.onUpdated.addListener(moved);
    chrome.tabs.onActivated.addListener(read);
    void read();
    return () => {
      chrome.storage.session.onChanged.removeListener(stored);
      chrome.tabs.onUpdated.removeListener(moved);
      chrome.tabs.onActivated.removeListener(read);
    };
  }, []);
  return [seen, setSeen] as const;
}

/** 今のタブの担当を選ぶ欄。本体の popup.html の、サイトの許可の左に出す。選択肢と名前は、Web UI の「割当」と同じ。変えられないときと失敗したときは、段の下に理由を出す */
export function Owner() {
  const [seen, setSeen] = useSeen();
  const [list, setList] = useState<Receivers | "failed" | null>(null);
  const [sent, setSent] = useState<{ tab: number; to: string; failed: boolean } | null>(null); // 最後に選んだもの。渡し終えたら null
  const ready = seen?.ready ?? false;
  const load = useCallback(() => ask<Receivers>("receivers").then(setList, () => setList("failed")), []);
  useEffect(() => {
    if (ready) void load();
  }, [ready, load]);
  if (!seen) return null;

  const { tab, holder, who } = seen;
  const { items, unavailable_hosts: lost } = list && list !== "failed" ? list : { items: [], unavailable_hosts: [] };
  const mine = sent?.tab === tab ? sent : null;
  const moving = mine && !mine.failed;
  const note = !ready ? text("owner_away") : list === "failed" ? text("owner_unlisted") : mine?.failed ? text("owner_failed") : "";
  const change = async (to: string) => {
    const now = { tab, to, failed: false };
    setSent(now);
    const held = await ask<Held>("assign", { tab, to }).catch(() => null);
    setSent((last) => (last !== now ? last : held ? null : { ...now, failed: true }));
    if (held) setSeen((last) => (last?.tab === tab ? { ...last, ...held } : last));
    else void load();
  };
  const options = ready ? [{ id: PC_USER, name: FREE_WORD, title: undefined }, ...receiverOptions(items, holder)] : [{ id: PC_USER, name: who || FREE_WORD, title: undefined }];
  return (
    <>
      {createPortal(
        <select
          aria-label={text("owner")}
          title={ready && !list ? text("owner_loading") : holder ? whoWord(holder) : who}
          disabled={!ready || !list || list === "failed" || !!moving}
          value={moving ? mine.to : (holder?.id ?? PC_USER)}
          onChange={(event) => void change(event.target.value)}
        >
          {options.map(({ id, name, title }) => (
            <option key={id} value={id} title={title} aria-label={title}>
              {name}
            </option>
          ))}
          {lost.map((host) => (
            <option key={`lost ${host}`} disabled>
              {text("owner_lost", host)}
            </option>
          ))}
        </select>,
        document.getElementById("owner")!,
      )}
      {note ? (
        <section className={s.section} role="status">
          <p className={s.warn}>{note}</p>
        </section>
      ) : null}
    </>
  );
}
