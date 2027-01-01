import { useState } from "react";
import type { Choice, Provider } from "../core/api.ts";
import { Dock } from "./Dock.tsx";
import { STARTABLE, pickOf, providerName, startBlock } from "../core/model.ts";
import { HostName } from "../shared/components/Identity.tsx";
import { Face, hostLook, type Host, type Open, type System } from "./parts.tsx";
import { Fetching, ModelPick } from "./Settings.tsx";
import { Write } from "./Talk.tsx";
import { NEW } from "../core/session.ts";
import s from "./system.module.css";

/** 新しいチャット。最初の発言を送ると始まる。sys は選んでいる接続先で、選び直すと書きかけ（文・添付・AI）ごとそのホストの新しいチャットへ移る */
export function StartForm({ sys, hosts, active, onOpen }: { sys: System; hosts: readonly Host[]; active: boolean; onOpen: Open }) {
  const { state, begin, chooseProvider } = sys;
  const { provider, capabilities } = state;
  const choices = state.catalog?.find((x) => x.provider === provider)?.selection;
  // モデルとエフォートは選んだ中身のもの。中身が替わったら、前の入力は使わない
  const [last, setLast] = useState<{ provider: Provider; chosen: Partial<Choice> } | null>(null);
  const chosen = last && last.provider === provider ? last.chosen : {};
  const blocks = STARTABLE.map((p) => ({ p, why: startBlock(p, capabilities) }));
  const unable = blocks.some((x) => x.p === provider && x.why !== "");
  const whys = [...new Set(blocks.flatMap((x) => x.why || []))];
  const starting = state.acting === NEW;
  const failed = state.failed[NEW];
  const moveTo = (to: System) => {
    if (to === sys) return;
    to.giveNew(sys.takeNew());
    onOpen(to, NEW);
  };
  return (
    <>
      <div className={s.scroller}>
        <div className={s.newForm}>
          {hosts.length > 1 ? (
            <>
              <p className={s.sheetLabel}>接続先</p>
              <div className={s.seg} role="group" aria-label="接続先">
                {hosts.map((h) => {
                  // 一度も読めていないホストは、書きかけも前の設定も読めていないので選ばせない
                  const look = hostLook(h);
                  const why = h.sys.state.status ? look.why : look.why || "まだ読めていない";
                  return (
                    <button key={h.sys.machine} type="button" aria-pressed={h.sys === sys} disabled={starting || !h.sys.state.status} onClick={() => moveTo(h.sys)}>
                      <HostName name={h.name} tone={h.sys.state.status ? look.tone : "off"} word={look.down ? "切断中" : look.word} why={why} />
                    </button>
                  );
                })}
              </div>
            </>
          ) : null}
          <p className={s.sheetLabel}>AI</p>
          <div className={s.engines} role="group" aria-label="AI">
            {blocks.map(({ p, why }) => (
              <button key={p} type="button" className={s.engineBtn} aria-pressed={p === provider} disabled={starting || why !== ""} onClick={() => chooseProvider(p)}>
                <Face provider={p} className={s.engineFace} />
                {providerName(p)}
              </button>
            ))}
          </div>
          {whys.map((why) => (
            <p key={why} className={s.note}>
              {blocks.flatMap((x) => (x.why === why ? providerName(x.p) : [])).join("・")}: {why}
            </p>
          ))}
          {choices ? <ModelPick choices={choices} chosen={chosen} disabled={starting} onPick={(x) => setLast({ provider, chosen: x })} /> : null}
          <Fetching sys={sys} provider={provider} />
          {failed ? (
            <p className={s.bad} role="alert">
              {failed}
            </p>
          ) : null}
        </div>
      </div>
      <Dock inside>
        <Write sys={sys} id={NEW} active={active} label="最初の発言" files block={starting ? "起動中" : state.acting !== null ? "ほかの操作を待っている" : unable ? "この AI は起動できない" : !choices ? "読み込み中" : ""} onSubmit={() => choices && void begin(provider, pickOf(choices, chosen))} />
      </Dock>
    </>
  );
}
