/** 終わった会話の帯と、統括がいないときの帯: 続きから起動する（押すとすぐ始まり、待つ間は押せない）。統括を再開できなければ、サーバー側での対処を案内する */
import { useState } from "react";
import { hhmm } from "../core/format.ts";
import type { Call, Choice, Partner } from "../core/api.ts";
import { KEEP, callKey, diffOf, isPartner, isReplaced, isWorker, partnerOf, providerName, resumeBlock, resumeRole, serverHelp, shortName, pickOf } from "../core/model.ts";
import { canAct, whyNot, type System } from "./parts.tsx";
import { Fetching, ModelPick } from "./Settings.tsx";
import { Dock } from "./Dock.tsx";
import { ReadPast } from "./Lists.tsx";
import { Lost, Write } from "./Talk.tsx";
import { FIRST, partnerId } from "../core/session.ts";
import s from "./system.module.css";

/** 今の統括が止まっているか（call が null なら、一度もいない） */
export const isDown = (sys: System, call: Call | null): boolean => {
  const lead = sys.state.status?.supervisor;
  return !!lead && !lead.front_running && (call === null || lead.front_id === call.id);
};

/** 今の統括が止まっている間の入力欄。書けるが送れない */
export const DownDock = ({ sys, id = FIRST, active }: { sys: System; id?: string; active: boolean }) => (
  <Dock>
    <Write sys={sys} id={id} active={active} label="統括へ送る" block="統括は止まっている" onSubmit={() => {}} />
  </Dock>
);

/** call は終わった会話（統括が一度もいなければ null） */
export function Stopped({ sys, call }: { sys: System; call: Call | null }) {
  const { state } = sys;
  const lead = state.status?.supervisor;
  const supervisor = !call || call.role === "supervisor";
  // 今の表が動いているか交代の途中なら、過去の統括は再開させず、残った文と失敗だけを出す
  const past = !!call && !!lead && isReplaced(call, lead);
  // パートナーの前の会話は、読むだけ
  const partner = call && partnerOf(call, state.status);
  const replaced = !!call && isPartner(call) && partner?.conversation_id !== call.id;
  const none = supervisor && !!lead && !lead.front_running && !lead.handover;
  const what = !supervisor ? "この会話は終わっている" : !call ? "統括がいない" : none ? "統括は止まっている" : "この統括は終わっている";
  const draft = call && !isDown(sys, call) ? state.drafts[call.id] : "";
  const files = call ? sys.attached.filter((x) => x.to === call.id).length : 0;
  const failed = call ? state.failed[call.id] : "";
  // 止まっている表だけに出す。能力をまだ読めていない間は、再開できないとは限らない
  const stuck = none && isDown(sys, call) && (!call || (!!state.capabilities && !!resumeBlock(call, state.capabilities)));
  // 再開は受け付けられたのに、発言の前に接続が終わった
  const fell = !!call && !call.running && state.resumed[call.id] === call.message_count && state.acting !== call.id;
  // 過去の統括を再開すると、表を引き継げる
  const others = stuck && state.calls.some((c) => c.role === "supervisor" && c.id !== call?.id && !c.running && !resumeBlock(c, state.capabilities));
  if (past && !failed && !files && !draft?.trim()) return null;
  return (
    <div className={s.banner}>
      {past ? null : (
        <p>
          {what}
          {call ? `（最後: ${[shortName(call), hhmm(call.updated_at)].filter(Boolean).join("・")}）` : ""}。
        </p>
      )}
      {past || (call && (isWorker(call) || replaced)) ? null : call ? <Resume key={callKey(call)} sys={sys} call={call} fell={fell} /> : null}
      {partner && !replaced ? <div className={s.bannerRow}><Renew sys={sys} p={partner} /></div> : null}
      {stuck ? <ReadPast sys={sys} /> : null}
      {stuck && lead.start_failure ? (
        <>
          {lead.start_failure.split("\n").map((line) => (
            <p key={line}>{line}</p>
          ))}
          <p>使えるようになると、統括が自動で始まる。</p>
        </>
      ) : stuck ? <p>{serverHelp(call)}{others ? "「履歴」の「統括」から、過去の統括を再開してもよい。" : ""}</p> : null}
      {failed ? (
        <p className={s.bad} role="alert">
          {failed}
        </p>
      ) : null}
      {(failed || fell) && none && !stuck && isDown(sys, call) ? <p className={s.note}>再開できないままなら、対象のホストで新しい統括を起動する。</p> : null}
      {files ? <p className={s.note}>添付 {files} 件は戻らない</p> : null}
      {/* 書いている間・送っている間に終わった文は、読めるように残す */}
      {draft ? <Lost text={draft} /> : null}
    </div>
  );
}

/** つながらないパートナーの帯: 理由と、新しい会話 */
export const Unlinked = ({ sys, p }: { sys: System; p: Partner }) => (
  <div className={`${s.banner} ${s.bannerBad}`} role="alert">
    <p>{p.failure}</p>
    <Renew sys={sys} p={p} />
  </div>
);

/** パートナーの新しい会話を始めるボタン。押すとすぐ始まり、今の会話は履歴に残る */
export function Renew({ sys, p }: { sys: System; p: Partner }) {
  const { state, renewTalk } = sys;
  const busy = p.starting || state.acting === partnerId(p.id);
  return (
    <button type="button" className={s.renew} disabled={busy || !canAct(sys) || state.acting !== null} title={whyNot(sys)} onClick={() => void renewTalk(p.id)}>
      {busy ? "準備中…" : "新しい会話で始める"}
    </button>
  );
}

/** 終わった会話の再開。発言は送らない。モデルとエフォートは、欄を開いて指定した項目だけ変える（Antigravity は再開のときしか変えられない）。fell は、再開した後、発言の前に接続が終わったか */
function Resume({ sys, call, fell }: { sys: System; call: Call; fell: boolean }) {
  const { state, resume, tune } = sys;
  // 選んだ項目。開いていなければ null。断られたときは、選び直せるように残す
  const [chosen, setChosen] = useState<Partial<Choice> | null>(null);
  const block = resumeBlock(call, state.capabilities);
  if (!state.status) return null;
  if (block) return <p className={s.note}>{block}</p>;
  // 開いたときの選択中は前回の設定。変えなければ指定せずに再開する
  const choices = chosen ? state.heads[call.id]?.selection : undefined;
  const pick = choices && chosen ? pickOf(choices, chosen) : call;
  const running = state.acting === call.id;
  const role = resumeRole(call, state.status.supervisor);
  return (
    <>
      {fell ? (
        <p className={s.bad} role="alert">
          再開後に接続が終わった
        </p>
      ) : null}
      {role && state.status.supervisor.front_id !== call.id ? <p className={s.note}>再開すると、{role}</p> : null}
      <div className={s.bannerRow}>
        <button type="button" disabled={!canAct(sys) || state.acting !== null} title={whyNot(sys)} onClick={() => void resume(call.id, choices ? diffOf(choices, pick) : KEEP)}>
          {running ? "再開中…" : `続きから起動（${shortName(call)}・${[providerName(call.provider), pick.model, pick.effort].filter(Boolean).join(" ")}）`}
        </button>
        <button
          type="button"
          className={s.link}
          aria-expanded={!!chosen}
          disabled={running}
          onClick={() => {
            setChosen(chosen ? null : {});
            if (!chosen) tune(call.id);
          }}
        >
          {chosen ? "閉じる" : "モデルを変えて再開…"}
        </button>
      </div>
      {chosen ? (
        <div className={s.tune}>
          {choices ? <ModelPick choices={choices} chosen={chosen} disabled={running} onPick={setChosen} /> : null}
          <Fetching sys={sys} provider={call.provider} />
        </div>
      ) : null}
    </>
  );
}
