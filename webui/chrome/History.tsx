import { useState } from "react";
import { Badge, type Tone } from "../shared/components/Status.tsx";
import { useStorage } from "./hooks.ts";
import { lookup, text } from "./text.ts";
import s from "./popup.module.css";

/** 本体の acts.js が書く控え */
type Act = { owner: string; act: number; at: number; who?: string; operation: string; steps?: string[]; site?: string; target?: string; state: string; reason?: string; step?: number };

const SHOWN = 30;
const TONES: Record<string, Tone> = { running: "run", asking: "warn", done: "ok", dialog: "warn", skipped: "warn", unknown: "bad" };
const label = (operation: string) => lookup(`op_${operation}`) || operation;
const clock = (time: number) => new Date(time).toLocaleTimeString("ja-JP", { hour: "2-digit", minute: "2-digit" });

function Row({ at, who, operation, steps, site, target, state, reason, step }: Act) {
  const result = state === "done" && (reason === "dialog" || reason === "skipped") ? reason : state;
  return (
    <li>
      <p className={s.act}><time>{clock(at)}</time><span>{who || text("unknown_chat")}</span></p>
      <p>{steps ? steps.map(label).join("・") : label(operation)}{target ? `「${target}」` : ""}</p>
      <p className={s.act}><Badge tone={TONES[result] ?? "off"}>{lookup(`was_${result}`)}{step ? `（${step}）` : ""}</Badge><span>{site}</span></p>
    </li>
  );
}

/** 会話が最近した操作。新しい順 */
export function History() {
  const [acts, setActs] = useState<readonly Act[]>([]);
  const [read] = useState(() => async () => setActs((await chrome.storage.session.get<{ acts: Act[] }>({ acts: [] })).acts));
  useStorage("acts", read);
  return acts.length ? <ul className={s.acts}>{acts.slice(-SHOWN).reverse().map((each) => <Row key={`${each.owner} ${each.act}`} {...each} />)}</ul> : <p className={s.note}>{text("history_none")}</p>;
}
