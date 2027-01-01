/**
 * 動いている会話のアイコンから開く面: 今のモデルとエフォートと、その変更。外を押すか Esc で閉じる。
 * 変更は次の発言から効く。応答は受付だけなので、結果が分かるまでは「変更待ち」とだけ出す。
 * 統括では、次の交代で起動する AI もここで選ぶ。表の統括なら、終わっていてもそれだけは選べる
 */
import { useEffect, useId, useRef, useState } from "react";
import type { Call, Choice } from "../core/api.ts";
import { KEEP, STARTABLE, callName, changing, partnerOf, diffOf, nowModelName, pickOf, providerName, readOnlyReason, startable } from "../core/model.ts";
import { onScroll } from "./dom.ts";
import { Seg, canAct, whyNot, type System } from "./parts.tsx";
import { Renew } from "./Stopped.tsx";
import { HostTag } from "../shared/components/Identity.tsx";
import { ModelPick } from "./Settings.tsx";
import s from "./system.module.css";

/** machine は会話の所属先のホスト（このホストなら ""） */
export type SheetAt = { el: HTMLElement; machine: string; id: string };

const CHANGE = { sending: "変更待ち", accepted: "変更待ち", unknown: "変更は未確認", done: "変更した", failed: "変更に失敗" } as const;

/** アイコンの下に、入らなければ上に置く。どちらにも入らなければ、画面の中に収める */
function place(p: HTMLElement, el: HTMLElement) {
  const r = el.getBoundingClientRect();
  // 開くときの動き（縮小）の途中でも、終わりの大きさで決める
  const box = { width: p.offsetWidth, height: p.offsetHeight };
  const down = r.bottom + 8 + box.height <= window.innerHeight - 8 || r.top - 8 < box.height;
  const top = down ? Math.max(8, Math.min(r.bottom + 8, window.innerHeight - box.height - 8)) : r.top - 8 - box.height;
  Object.assign(p.style, { left: `${Math.max(12, Math.min(r.left, window.innerWidth - box.width - 12))}px`, top: `${top}px` });
  p.dataset.dir = down ? "down" : "up";
}

/** sys は、開いた会話の所属先のもの */
export function ModelSheet({ sys, at, onClose }: { sys: System; at: SheetAt | null; onClose: () => void }) {
  const ref = useRef<HTMLDivElement>(null);
  const head = useId();
  const id = at?.id ?? "";
  const call = sys.state.calls.find((c) => c.id === id);
  // 終わった会話には変えられるものが無いので、開いている間に終わったら閉じる。パートナーの今の会話は、止まっていても新しくできる
  const running = !!call?.running;
  const partner = call && partnerOf(call, sys.state.status);
  const renewable = partner?.conversation_id === id;
  const able = running || renewable || (!!call && call.id === sys.state.status?.supervisor.front_id);
  useEffect(() => {
    const p = ref.current;
    if (!p || !at || !able) return;
    p.showPopover();
    const put = () => (at.el.isConnected ? place(p, at.el) : p.hidePopover());
    put();
    const ro = new ResizeObserver(put);
    ro.observe(p);
    window.addEventListener("resize", put);
    const unscroll = onScroll(at.el, put);
    return () => {
      ro.disconnect();
      window.removeEventListener("resize", put);
      unscroll();
      p.hidePopover();
    };
  }, [at, able]);
  return (
    <div ref={ref} popover="auto" className={s.sheet} role="dialog" aria-labelledby={head} onToggle={(e) => e.newState === "closed" && onClose()}>
      <div className={s.sheetHead}>
        <b id={head}>{!able || running ? "モデル" : renewable ? "会話" : "次の統括"}</b>
        <button type="button" className={s.sheetX} aria-label="閉じる" onClick={() => ref.current?.hidePopover()}>
          ✕
        </button>
      </div>
      {call ? (
        <>
          <p className={s.sheetWho}>
            {partner ? `${partner.name}（${call.id}）` : callName(call)} <HostTag name={sys.machine} />
          </p>
          {running ? <Body key={`${sys.machine}/${id}`} sys={sys} call={call} /> : null}
          {call.role === "supervisor" ? <Next sys={sys} label={running} /> : null}
          {partner && renewable ? <Renew sys={sys} p={partner} /> : null}
        </>
      ) : null}
    </div>
  );
}

/** 次の交代で新しく起動する統括の AI。sys のホストの設定で、選べる AI が 2 つ以上あるときだけ出す。押すとすぐに変わる */
function Next({ sys, label }: { sys: System; label: boolean }) {
  const { status, capabilities, acting } = sys.state;
  const next = status?.supervisor.next_provider;
  const list = STARTABLE.filter((p) => startable(p, capabilities));
  if (!next || list.length < 2) return null;
  return (
    <div className={s.sheetNext} title={whyNot(sys)}>
      {label ? <p className={s.sheetLabel}>次の統括</p> : null}
      <Seg label="次の統括" items={list.map((p) => ({ id: p, name: providerName(p) }))} pick={next} disabled={!canAct(sys) || acting !== null} onPick={(p) => p !== next && void sys.setNext(p)} />
    </div>
  );
}

function Body({ sys, call }: { sys: System; call: Call }) {
  const { state, change } = sys;
  const { id } = call;
  const [chosen, setChosen] = useState<Partial<Choice>>({});
  const x = state.heads[id];
  const able = state.capabilities?.find((c) => c.provider === call.provider);
  // エフォートを選べないモデルと、まだ分からないものを分ける
  const plain = !!x?.models && x.selection.models.some((m) => m.id === x.selection.model && !m.efforts.length);
  const diff = x ? diffOf(x.selection, pickOf(x.selection, chosen)) : KEEP;
  const last = state.changes[id];
  const can = !readOnlyReason(call) && startable(call.provider, state.capabilities) && able?.switch === "next";
  return (
    <>
      <p className={s.sheetNow} title={x?.selection.model}>
        <b>{(x && nowModelName(x)) || "不明"}</b>・エフォート <b>{x?.selection.effort || (plain ? "なし" : "不明")}</b>
      </p>
      {x?.models ? null : <p className={s.sheetNote}>読み込み中…</p>}
      {x ? <ModelPick choices={x.selection} chosen={chosen} disabled={!can} onPick={setChosen} /> : null}
      <button
        type="button"
        className={s.primaryWide}
        disabled={!can || !canAct(sys) || state.acting !== null || changing(last) || (!diff.model && !diff.effort)}
        title={whyNot(sys)}
        onClick={() => {
          setChosen({});
          void change(id, diff);
        }}
      >
        切り替える
      </button>
      {last ? (
        <p className={s.sheetNote} role="status" data-warn={last.state === "failed" || last.state === "unknown" || undefined}>
          {CHANGE[last.state]}
        </p>
      ) : null}
    </>
  );
}
