import { useEffect, useState } from "react";
import type { StreamAsk } from "../../runtime/chrome/extension/consent.js";
import { Button } from "../shared/components/Button.tsx";
import { Card } from "../shared/components/Card.tsx";
import { parts, text } from "./text.ts";
import s from "./popup.module.css";

/** アイコンを押すのを待っている配信。Chrome は、ユーザーが今見ているタブで押したときにだけ取得を許す。今のタブの分はこの画面が開いた時点で始まるので、違うタブの分だけを出す。断るのは Web UI で行う。 */
export function Stream({ ask: { who, site, place } }: { ask: StreamAsk }) {
  const [title, setTitle] = useState<string | null>(null);
  useEffect(() => {
    chrome.tabs.query({ active: true, currentWindow: true }).then(async ([now]) => setTitle(now?.id === place ? null : ((await chrome.tabs.get(place)).title ?? ""))).catch(() => {});
  }, [place]);
  const show = async () => chrome.windows.update((await chrome.tabs.update(place, { active: true }))!.windowId, { focused: true });
  if (title === null) return null;
  const words = parts("ask_stream", [who || text("unknown_chat"), title || site]).map((each, at) => (at % 2 ? <b key={at}>{each}</b> : each)); // 会話やページの文なので、いつも文字として入れる。
  return (
    <Card tone="warn" title={words} actions={<Button onClick={show}>{text("stream_show")}</Button>}>
      <p className={s.note}>{text("stream_note")}</p>
    </Card>
  );
}
