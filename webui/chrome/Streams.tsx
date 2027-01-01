import { useEffect, useState } from "react";
import type { StreamAsk } from "../../runtime/chrome/extension/consent.js";
import { Button } from "../shared/components/Button.tsx";
import { Card } from "../shared/components/Card.tsx";
import { parts, text } from "./text.ts";
import s from "./popup.module.css";

/** タブの配信の許可。Chrome は、本人が今見ているタブで拡張のアイコンを押したときにだけ取得を許すので、違うタブなら先に表示してもらう。表示すると、この画面は閉じる。断るのは Web UI で行う。 */
export function Stream({ ask: { id, who, site, place }, held }: { ask: StreamAsk; held: boolean }) {
  const [tab, setTab] = useState<{ title: string; seen: boolean } | null>(null);
  useEffect(() => {
    chrome.tabs.query({ active: true, currentWindow: true }).then(async ([now]) => setTab({ title: (await chrome.tabs.get(place)).title ?? "", seen: now?.id === place })).catch(() => {});
  }, [place]);
  const show = async () => chrome.windows.update((await chrome.tabs.update(place, { active: true }))!.windowId, { focused: true });
  if (!tab) return null;
  const question = parts("ask_stream", [who || text("unknown_chat"), tab.title || site]).map((each, at) => (at % 2 ? <b key={at}>{each}</b> : each)); // 会話やページの文なので、いつも文字として入れる。
  return (
    <Card tone="warn" title={question} actions={tab.seen ? <Button disabled={held} onClick={() => void chrome.runtime.sendMessage({ allow: id })}>{text("stream_allow")}</Button> : <Button onClick={show}>{text("stream_show")}</Button>}>
      <p className={s.note}>{text("stream_note")}</p>
      <p className={s.note}>{text(tab.seen ? "stream_until" : "stream_away")}</p>
    </Card>
  );
}
