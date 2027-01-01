/** モデルとエフォートを選ぶ部品（新しいチャット・再開・動いている会話の変更で共用）と、候補の取り直し */
import { hhmm } from "../core/format.ts";
import type { Choice, Selection } from "../core/api.ts";
import { pickOf } from "../core/model.ts";
import { Seg, canAct, whyNot, type System } from "./parts.tsx";
import { catalogId } from "../core/session.ts";
import s from "./system.module.css";

/** chosen は押して選んだ項目だけ。選んでいない項目は、開いたときの値が選択中になる */
export function ModelPick({ choices, chosen, disabled, onPick }: { choices: Selection; chosen: Partial<Choice>; disabled: boolean; onPick: (x: Partial<Choice>) => void }) {
  const pick = pickOf(choices, chosen);
  const efforts = choices.models.find((m) => m.id === pick.model)?.efforts ?? [];
  return (
    <>
      <p className={s.sheetLabel}>モデル</p>
      <Seg label="モデル" items={choices.models} pick={pick.model} disabled={disabled} onPick={(model) => onPick({ ...chosen, model })} />
      {efforts.length ? (
        <>
          <p className={s.sheetLabel}>エフォート（推論の強さ）</p>
          <Seg label="エフォート" items={efforts.map((x) => ({ id: x, name: x }))} pick={pick.effort} disabled={disabled} onPick={(effort) => onPick({ ...chosen, effort })} />
        </>
      ) : null}
    </>
  );
}

/** モデルの取得の様子: 取得中と、失敗したときの控えの時刻と取り直し */
export function Fetching({ sys, provider }: { sys: System; provider: string }) {
  const { state, refetch } = sys;
  const x = state.catalog?.find((y) => y.provider === provider);
  if (!x?.failed) return x?.models ? null : <p className={s.note}>読み込み中…</p>;
  return (
    <p className={s.refetch}>
      <span>モデルを取得できなかった{x.models && x.fetched_at ? `（${hhmm(x.fetched_at)} の一覧）` : ""}</span>
      <button type="button" className={s.link} title={whyNot(sys)} disabled={!canAct(sys) || state.acting !== null} onClick={() => void refetch(provider)}>
        {state.acting === catalogId(provider) ? "取得中…" : "再取得"}
      </button>
    </p>
  );
}
