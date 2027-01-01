/** 「チャット」の一覧の一番下に続くパートナー: 全部のホストのパートナーを、設定の順に並べる。前の会話は、開いたときにだけ読む。読み込み中・切断中は、上のチャットの一覧（Asks）が知らせる */
import { useState } from "react";
import type { Partner } from "../core/api.ts";
import { HostTag } from "../shared/components/Identity.tsx";
import { Calls, ReadPast, emptyOf, readNow, type ListProps } from "./Lists.tsx";
import { awaitsUser, callState, isPartner, partnerState, providerName } from "../core/model.ts";
import { PartnerFace, isCut, useIcon, type Host } from "./parts.tsx";
import { HeadRow } from "./Rows.tsx";
import { Renew } from "./Stopped.tsx";
import { headInfo, mixCalls } from "./view.ts";
import s from "./system.module.css";

const partnersOf = (h: Host): readonly Partner[] => h.sys.state.status?.partners ?? [];

export function Partners(list: ListProps) {
  const { hosts } = list;
  const [past, setPast] = useState(false);
  const rows = hosts.flatMap((host) => partnersOf(host).map((p) => ({ host, p })));
  const broken = hosts.flatMap((host) => (host.sys.state.status?.partners_failure ? [{ host, why: host.sys.state.status.partners_failure }] : []));
  const old = past ? mixCalls(hosts, isPartner).filter(({ host, call }) => !partnersOf(host).some((p) => p.conversation_id === call.id)) : [];
  if (!hosts.some(readNow)) return null;
  return (
    <nav className={s.list} aria-label="パートナーのリスト">
      {broken.map(({ host, why }) => (
        <p key={host.sys.machine} className={s.bad} role="alert">
          {host.tag ? `${host.tag}: ` : ""}
          {why}
        </p>
      ))}
      {rows.length ? (
        <ul className={`${s.taskList} ${s.partners}`}>
          {rows.map(({ host, p }) => (
            <PartnerRow key={`${host.sys.machine}/${p.id}`} {...list} host={host} p={p} />
          ))}
        </ul>
      ) : null}
      <details className={s.pastTalks} onToggle={(e) => setPast(e.currentTarget.open)}>
        <summary>前の会話</summary>
        {past ? (
          <>
            {hosts.map(({ sys }) => (
              <ReadPast key={sys.machine} sys={sys} />
            ))}
            <Calls {...list} rows={old} empty={emptyOf(hosts, (h) => h.sys.state.past, "前の会話は無い")} />
          </>
        ) : null}
      </details>
    </nav>
  );
}

function PartnerRow({ host, sel, p, onOpen, onFace }: ListProps & { host: Host; p: Partner }) {
  const { sys, tag } = host;
  const icon = useIcon(sys, p);
  const call = sys.state.calls.find((c) => c.id === p.conversation_id);
  const face = <PartnerFace icon={icon} className={s.face} />;
  const down = isCut(host);
  const state = partnerState(p, call, sys.state.status);
  // 本人の対応待ちは、切れている間も前回の内容で残す
  const asks = !!call && awaitsUser(call, sys.state.status);
  const lamp = !down ? state.lamp : asks ? "ask" : null;
  const note = state.word;
  const { model, effort, ctx } = headInfo(call && sys.state.heads[call.id]);
  return (
    <>
      {call ? (
        <HeadRow
          host={host}
          sel={sel}
          call={call}
          name={p.name}
          face={face}
          lamp={lamp}
          note={note}
          label={[`${tag ? `${tag} の ` : ""}${p.name}（${providerName(call.provider)}）`, down ? "切断中" : note || callState(call).word, asks ? "本人の対応待ち" : "", model, effort, ctx?.title].filter(Boolean).join("・")}
          sheet="設定"
          onOpen={onOpen}
          onFace={onFace}
        />
      ) : (
        <li className={`${s.taskRow} ${s.agentRow}`}>
          <span className={s.taskFace}>
            {face}
            {lamp ? <i className={s.workerLamp} data-lamp={lamp} aria-hidden /> : null}
          </span>
          <span className={`${s.taskName} ${s.agentName}`}>
            <span className={s.agentShort}>{p.name}</span>
            <HostTag name={tag} down={down} />
            <span className={s.agentInfo}>{note}</span>
          </span>
        </li>
      )}
      {p.failure ? (
        <li className={s.partnerWhy}>
          {p.failure}
          {call ? null : <Renew sys={sys} p={p} />}
        </li>
      ) : null}
    </>
  );
}
