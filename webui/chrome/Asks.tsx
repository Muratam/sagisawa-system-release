import type { ReactNode } from "react";
import { decide, type ActAsk, type Ask, type Page, type SiteAsk } from "../../runtime/chrome/extension/consent.js";
import { permit } from "../../runtime/chrome/extension/permits.js";
import { Button } from "../shared/components/Button.tsx";
import { Card } from "../shared/components/Card.tsx";
import { Badge } from "../shared/components/Status.tsx";
import { Icon } from "../shared/icons/Icon.tsx";
import { useHeld } from "./hooks.ts";
import { parts, text } from "./text.ts";
import s from "./popup.module.css";

/** 尋ねる文。依頼元やサイトは、周りの文と見分けられるようにする。ページや会話の文なので、いつも文字として入れる。 */
const question = (name: "ask_read" | "ask_operate" | "ask_act" | "ask_upload", ...values: string[]) =>
  parts<ReactNode>(name, values).map((each, at) => (at % 2 ? <b key={at}>{each}</b> : each));

/** 埋め込みの枠なら、どのページの中のものか。 */
const Inside = ({ page }: { page?: Page }) => (page ? <p className={s.note}>{text("ask_frame", page.title, page.sites.join(" › "))}</p> : null);

type Props<T> = { ask: T; held: boolean };

function SiteCard({ ask: { who, site, needs, page }, held }: Props<SiteAsk>) {
  return (
    <Card tone="warn" title={question(`ask_${needs}`, who || text("unknown_chat"), site)} actions={
      <>
        <Button onClick={() => permit(site, "deny")}>{text("deny")}</Button>
        {needs === "read" ? <Button disabled={held} onClick={() => permit(site, "read")}>{text("allow_read")}</Button> : null}
        <Button disabled={held} onClick={() => permit(site, "operate")}>{text("allow_operate")}</Button>
      </>
    }>
      <Inside page={page} />
    </Card>
  );
}

const amount = (size: number) => (size < 1024 ? `${size} B` : size < 1024 ** 2 ? `${(size / 1024).toFixed(1)} KiB` : `${(size / 1024 ** 2).toFixed(1)} MiB`);

function ActCard({ ask: { id, who, site, important, answer, page }, held }: Props<ActAsk>) {
  const { name, files, title, fields = [], omitted, text: said, final } = important;
  return (
    <Card tone={final ? "bad" : "warn"} title={question(files ? "ask_upload" : "ask_act", who || text("unknown_chat"), site, name)} actions={
      <>
        <Button onClick={() => decide(id, "no")}>{text("act_no")}</Button>
        {answer ? null : <Button disabled={held} onClick={() => decide(id, "once")}>{text("act_once")}</Button>}
      </>
    }>
      <Inside page={page} />
      {final ? <p className={s.final}><Icon name="warn" />{text("act_final")}</p> : null}
      <div className={s.detail} tabIndex={0}>
        {files?.map((file, at) => <p key={at}><Icon name="file" /> {file.name}（{amount(file.size)}）</p>)}
        {title ? <p>{title}</p> : null}
        {fields.map((field, at) => <p key={at}><span className={s.field}>{field.name}:</span> {field.value}</p>)}
        {omitted ? <p>{text("act_omitted", String(omitted))}</p> : null}
        {said ? <p>{said}</p> : null}
      </div>
      {answer ? <Badge tone="ok">{text("act_done")}</Badge> : <p className={s.note}>{text("act_note")}</p>}
    </Card>
  );
}

/** 確認待ち。許可のボタンだけは、画面が変わった直後に押せない。断るのは、いつでも押せる。 */
export function Asks({ asks, changes }: { asks: readonly Ask[]; changes: number }) {
  const held = useHeld(changes);
  if (!asks.length) return null;
  return (
    <section className={s.asks}>
      <h2 className={s.heading}>{text("asks")}<span className={s.count}>{asks.length}</span></h2>
      {asks.map((ask) => (ask.kind === "site" ? <SiteCard key={ask.id} ask={ask} held={held} /> : <ActCard key={ask.id} ask={ask} held={held} />))}
    </section>
  );
}
