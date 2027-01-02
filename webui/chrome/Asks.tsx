import { useId, useState } from "react";
import type { PcAnswer } from "../core/api.ts";
import { needsWord } from "../core/model.ts";
import { Button } from "../shared/components/Button.tsx";
import { Card } from "../shared/components/Card.tsx";
import { Icon } from "../shared/icons/Icon.tsx";
import { useHeld } from "../shared/useHeld.ts";
import { AskFacts, Fact } from "../system/AskFacts.tsx";
import { answerWord, askNote, GRADES, UNTOLD, unusedWord } from "../system/pcTexts.ts";
import { ask as tell, type Ask, type Seen } from "./desk.ts";
import { lookup, text } from "./text.ts";
import s from "./popup.module.css";

const whoOf = ({ who }: Ask) => who || text("unknown_chat");

/** 確認待ち。1 回だけの許可は、中身の全部を見せてからここで答える。サイトの許可は、上の段（本体の popup.html）で選ぶので、待っていることだけを伝える。配信は Streams.tsx。waiting は、答えていないものの全部の件数 */
export function Asks({ waiting, seen }: { waiting: number; seen: Seen }) {
  const head = useId();
  const [sending, setSending] = useState("");
  const [failure, setFailure] = useState("");
  const held = useHeld(JSON.stringify([waiting, seen, failure]));
  const { asks } = seen;
  if (!waiting && !asks.length && !failure) return null;
  const once = asks.filter(({ content }) => content);
  const sites = asks.filter(({ needs }) => needs === "read" || needs === "operate");
  const send = async ({ id, revision }: Ask, answer: PcAnswer) => {
    setSending(id);
    setFailure("");
    await tell("answer", { id, revision, answer }).catch(({ message }: Error) => setFailure(lookup(`ask_${message}`) || text("ask_failed")));
    setSending("");
  };
  return (
    <section className={`${s.section} ${s.confirm}`} aria-labelledby={head}>
      <div className={s.asked}>
        <h2 id={head}>
          <Icon name="warn" />
          {waiting || !once.length ? text("waiting", String(waiting)) : text("ask_allowed")}
        </h2>
        {once.length ? <span>{text("ask_found")}</span> : null}
      </div>
      {failure ? (
        <p className={s.warn} role="alert">
          {failure}
        </p>
      ) : null}
      {waiting && !asks.length ? <p className={s.warn}>{text("waiting_unread")}</p> : null}
      {once.length ? (
        <ul className={s.asks} aria-label={text("ask_once")}>
          {once.map((ask) => (
            <li key={ask.id}>
              <Once ask={ask} tab={seen.tab} held={held || sending !== ""} onAnswer={(answer) => void send(ask, answer)} />
            </li>
          ))}
        </ul>
      ) : null}
      {sites.length ? (
        <>
          <h3 className={s.sites}>{text("ask_sites")}</h3>
          <ul className={s.asks}>
            {sites.map((ask) => (
              <li key={ask.id} className={`${s.note} ${s.site}`}>
                {text("ask_site", whoOf(ask), ask.site, GRADES[ask.needs as "read" | "operate"].name)}
                {text(ask.inside.length ? "ask_site_inside" : ask.place === seen.tab && ask.site === seen.site ? "ask_site_here" : "ask_site_away")}
                {ask.requests.length ? null : UNTOLD}
              </li>
            ))}
          </ul>
        </>
      ) : null}
    </section>
  );
}

/** 1 回だけの許可。並びが変わった直後にほかの確認へ答えないように、「拒否」も少しの間押せなくする */
function Once({ ask, tab, held, onAnswer }: { ask: Ask; tab: number; held: boolean; onAnswer: (answer: PcAnswer) => void }) {
  const { site, inside, needs, choices, answer, until, requests, place, title } = ask;
  const content = ask.content && { ...ask.content, omitted_count: ask.content.omitted };
  return (
    <Card
      tone={answer ? "plain" : content?.final ? "bad" : "warn"}
      title={<b>{needsWord({ needs, action: needs === "act" || needs === "upload" ? (content?.action ?? null) : null })}</b>}
      actions={choices.map((each) => (
        <Button key={each} disabled={held} aria-label={`${answerWord(each, ask)}: ${content?.action}（${whoOf(ask)}）`} onClick={() => onAnswer(each)}>
          {answerWord(each, ask)}
        </Button>
      ))}
    >
      <div className={s.facts}>
        <AskFacts ask={{ target_name: site || "Chrome", origin: null, inside_sites: inside, needs, content }} who={whoOf(ask)}>
          {place === null ? null : <Fact name={text("ask_tab")}>{place === tab ? text("ask_tab_here") : <bdi>{text("ask_tab_away", title)}</bdi>}</Fact>}
        </AskFacts>
        <p className={s.note}>{answer ? unusedWord(until === null ? null : new Date(until).toISOString()) : askNote({ needs, feature: "chrome", choices })}</p>
        {requests.length ? null : <p className={s.note}>{UNTOLD}</p>}
      </div>
    </Card>
  );
}
