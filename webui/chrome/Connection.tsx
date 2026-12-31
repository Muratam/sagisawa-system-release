import { useState } from "react";
import { HOST } from "../../runtime/chrome/extension/host.js";
import { readStatus } from "../../runtime/chrome/extension/status.js";
import { Button } from "../shared/components/Button.tsx";
import { Badge, type Tone } from "../shared/components/Status.tsx";
import { useStorage } from "./hooks.ts";
import { lookup, text } from "./text.ts";
import s from "./popup.module.css";

const TONES: Record<string, Tone> = { connected: "ok", connecting: "run", busy: "warn", stopped: "bad" };

// 本人の選択を書くだけで、つなぐのも切るのも background.js。stops を消すと、これまでの緊急停止を知ったうえでの「接続」になる。
const choose = (choice: object) => void chrome.storage.local.set(choice);

/** 接続先と状態。緊急停止は本体の popup.html にあり、ここには解除だけを置く。 */
export function Connection() {
  const [status, setStatus] = useState<Awaited<ReturnType<typeof readStatus>> | null>(null);
  const [read] = useState(() => {
    // ほかのプロファイルで緊急停止か解除をしたかもしれないので、開くたびに尋ねる。
    chrome.runtime.sendNativeMessage(HOST, { stop: null }).then(({ stopped }) => chrome.storage.session.set({ stopped }), () => {});
    return async () => setStatus(await readStatus());
  });
  useStorage("mode state stopped", read);
  if (!status) return null;
  const { mode, state, halted, now } = status;
  const host = (now === "connected" && state.host) || text("host_none");
  const help = mode === "stopped" && state.state === "undelivered" ? "undelivered" : now;
  const detail = [lookup(`help_${help}`), now === "connecting" && state.detail].filter(Boolean).join(" ");
  return (
    <section className={s.connection}>
      <div className={s.line}>
        <Badge tone={TONES[now] ?? "off"}>{lookup(`state_${now}`) || text("state_connecting")}</Badge>
        <span className={s.host} title={host}><span className={s.name}>{text("host")}</span> {host}</span>
        {now === "off" ? <Button kind="primary" onClick={() => choose({ mode: "on", stops: null })}>{text("connect")}</Button> : null}
        {!halted && mode === "on" ? <Button onClick={() => choose({ mode: "off" })}>{text("disconnect")}</Button> : null}
      </div>
      {detail ? <p className={s.note}>{detail}</p> : null}
      {halted ? <Button onClick={() => choose({ mode: "released" })}>{text("release")}</Button> : null}
    </section>
  );
}
