/** 右の欄「作業中」の行: 全部のホストの統括、未完了のタスクとそのワーカー。並びと言葉は view.ts が決める。番号はホストごとに重なるので、行はいつもホストと番号の組で扱う */
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { Icon } from "../shared/icons/Icon.tsx";
import { onScroll } from "./dom.ts";
import { tipPlace } from "./side.ts";
import type { Call } from "../core/api.ts";
import { HostTag } from "../shared/components/Identity.tsx";
import { callName, callState, knownAlerts, providerName, type Lamp } from "../core/model.ts";
import { Face, LampDot, Named, hostLook, isCut, pressable, type Host, type Open, type System } from "./parts.tsx";
import { headInfo, type TaskRow, type WorkerRow } from "./view.ts";
import s from "./system.module.css";

type OnFace = (el: HTMLElement, sys: System, id: string) => void;

/** 左に開いている会話の行か。sel は会話を開いているホスト */
const isOpen = (sel: System | null, sys: System, id: string | null) => (!!id && sel?.machine === sys.machine && sel.state.picked === id) || undefined;
/** 読み上げの文の頭に付ける所属先 */
const of = (tag: string) => (tag ? `${tag} の ` : "");

/**
 * 1 つのホストの統括。動いているものが無ければ、終わった表の統括。アイコンを押すと設定の面、行を押すとその会話。
 * ホストの様子（切断・再起動待ち）と異常の赤い印は、表の統括の行に付ける
 */
export function Heads({ host, sel, busy, onOpen, onFace }: { host: Host; sel: System | null; busy: Readonly<Record<string, number>>; onOpen: Open; onFace: OnFace }) {
  const { sys, tag } = host;
  const { calls, heads, status } = sys.state;
  const look = hostLook(host);
  // 切れた時刻は、なぞったときに出す
  const state = tag && look.down ? "切断中" : look.word;
  const running = calls.filter((c) => c.role === "supervisor" && c.running);
  const front = status?.supervisor.front;
  const list = running.length ? running : calls.filter((c) => c.number === front);
  const lead = list.find((c) => c.number === front) ?? list[0];
  // 交代中なら、前任の行（終了していれば後任の行）に出す
  const next = status?.supervisor.handover?.successor;
  const alerts = look.alert ? [...new Set(knownAlerts(sys.state)?.map((a) => a.text))] : [];
  if (!lead) {
    const word = state || (status ? "いない" : "読み込み中…");
    return (
      <li className={`${s.taskRow} ${s.agentRow}`} title={[look.word, ...alerts, look.why].filter(Boolean).join("\n") || undefined}>
        <span className={s.taskFace}>
          <span className={`${s.face} ${s.faceEmpty}`} aria-hidden />
          <LampDot lamp={look.alert ? "bad" : null} className={s.workerLamp} />
        </span>
        <span className={`${s.taskName} ${s.agentName}`}>
          <span className={s.agentShort}>統括</span>
          <HostTag name={tag} down={look.down} />
          <span className={s.agentInfo}>{word}</span>
        </span>
      </li>
    );
  }
  return list.map((c) => {
    const { word, lamp } = callState(c, busy[c.id]);
    const { model, effort, ctx } = headInfo(heads[c.id]);
    const main = c === lead;
    const move = !next || !main ? "" : c.number === next ? "交代中（後任）" : `交代中 → ${next}`;
    const note = (main && state) || (c.running ? "" : word);
    const label = [`${of(tag)}${callName(c)}（${providerName(c.provider)}）`, move, main ? look.word : "", look.down ? "" : word, model, effort, ctx?.title, ...(main ? [...alerts, look.why] : [])].filter(Boolean).join("・");
    return (
      <HeadRow
        key={c.id}
        host={host}
        sel={sel}
        call={c}
        name={c.number}
        face={<Face provider={c.provider} className={s.face} />}
        lamp={look.down ? null : main && look.alert ? "bad" : lamp}
        move={move}
        note={note}
        label={label}
        sheet="設定・次の統括"
        onOpen={onOpen}
        onFace={onFace}
      />
    );
  });
}

/** 統括とパートナーの行。アイコンを押すと設定の面、行を押すとその会話。move は名前の横、note は右端の様子（無ければモデル・エフォート・文脈の使用率）、sheet は設定の面の説明 */
export function HeadRow({ host, sel, call, name, face, lamp, move = "", note, label, sheet, onOpen, onFace }: { host: Host; sel: System | null; call: Call; name: string; face: React.ReactNode; lamp: Lamp; move?: string; note: string; label: string; sheet: string; onOpen: Open; onFace: OnFace }) {
  const { sys, tag } = host;
  const { model, effort, ctx } = headInfo(sys.state.heads[call.id]);
  return (
    <li className={`${s.taskRow} ${s.agentRow} ${s.taskOpen}`} aria-current={isOpen(sel, sys, call.id)} aria-label={label} title={label} {...pressable(() => onOpen(sys, call.id))}>
      <span className={s.taskFace}>
        <button type="button" className={s.faceBtn} aria-label={`${of(tag)}${name} の設定`} title={sheet} onClick={(e) => onFace(e.currentTarget, sys, call.id)}>
          {face}
        </button>
        <LampDot lamp={lamp} className={s.workerLamp} />
      </span>
      <span className={`${s.taskName} ${s.agentName}`}>
        <span className={s.agentShort}>{name}</span>
        <HostTag name={tag} down={isCut(host)} />
        {move ? <span className={s.agentMove}>{move}</span> : null}
        <span className={s.agentInfo}>
          {note || (
            <>
              {model ? <span className={s.agentModel}>{model}</span> : null}
              {effort ? <span className={s.agentEffort}>{effort}</span> : null}
              {ctx ? (
                <span className={s.agentCtx} data-tone={ctx.tone}>
                  {ctx.pct === null ? null : (
                    <span className={s.agentBar} aria-hidden>
                      <span className={s.agentBarFill} style={{ width: `${ctx.pct}%` }} />
                    </span>
                  )}
                  {ctx.word}
                </span>
              ) : null}
            </>
          )}
        </span>
      </span>
    </li>
  );
}

/** ワーカーのアイコン。動いていれば、押すと統括やチャットと同じ設定の面 */
function WorkerFace({ sys, call, lamp, onFace }: { sys: System; call: Call; lamp: WorkerRow["lamp"]; onFace: OnFace }) {
  return (
    <>
      {call.running ? (
        <button type="button" className={s.faceBtn} aria-label={`${callName(call)} の設定`} title="設定" onClick={(e) => onFace(e.currentTarget, sys, call.id)}>
          <Face provider={call.provider} className={s.face} />
        </button>
      ) : (
        <Face provider={call.provider} className={s.face} />
      )}
      <LampDot lamp={lamp} className={s.workerLamp} />
    </>
  );
}

/** loose は、上にタスクの行が無いもの。印はそのときだけ付ける（あれば、タスクの行にある） */
function WorkerLine({ host, sel, w, loose = false, onOpen, onFace }: { host: Host; sel: System | null; w: WorkerRow; loose?: boolean; onOpen: Open; onFace: OnFace }) {
  const { sys, tag } = host;
  const down = isCut(host);
  return (
    <li className={`${s.taskRow} ${s.workerLine} ${loose ? s.workerLoose : ""} ${s.taskOpen}`} aria-current={isOpen(sel, sys, w.call.id)} data-down={down || undefined} aria-label={`${of(tag)}ワーカー ${w.name}（${providerName(w.call.provider)}・${w.word}）`} {...pressable(() => onOpen(sys, w.call.id))}>
      <span className={s.taskFace}>
        <WorkerFace sys={sys} call={w.call} lamp={down ? null : w.lamp} onFace={onFace} />
      </span>
      <span className={s.taskName}>
        {w.name} {loose ? <HostTag name={tag} down={down} /> : null}
      </span>
      <span className={s.taskSteps}>{w.word}</span>
    </li>
  );
}

/** なぞってから出すまでと、外れてから消すまで（隣の行へ移る間に消さない） */
const TIP_DELAY_MS = 250;
const TIP_LEAVE_MS = 80;

/** 統括の行（children）と、区切りの線の下の未完了のタスク（無ければ線も出さない）。read は、全部のホストを読めたか。結び付く会話が 1 つなら押すとその会話、2 つ以上なら下の行から開く。無ければ押せない。なぞると詳しい様子（なぞれない端末では出さない） */
export function TaskRows({ rows, loose, sel, read, onOpen, onFace, children }: { rows: readonly { host: Host; row: TaskRow }[]; loose: readonly { host: Host; w: WorkerRow }[]; sel: System | null; read: boolean; onOpen: Open; onFace: OnFace; children: React.ReactNode }) {
  const [tip, setTip] = useState<{ id: string; el: HTMLElement } | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const hide = useCallback(() => {
    clearTimeout(timer.current);
    setTip(null);
  }, []);
  // 送ると行の位置がずれる
  useEffect(() => {
    if (!tip) return;
    return onScroll(tip.el, hide);
  }, [tip, hide]);
  useEffect(() => () => clearTimeout(timer.current), []);
  const enter = (id: string, e: React.PointerEvent<HTMLElement>) => {
    if (e.pointerType === "touch" || !window.matchMedia("(hover: hover)").matches) return;
    const el = e.currentTarget;
    clearTimeout(timer.current);
    if (tip) setTip({ id, el });
    else timer.current = setTimeout(() => setTip({ id, el }), TIP_DELAY_MS);
  };
  const leave = () => {
    clearTimeout(timer.current);
    timer.current = setTimeout(hide, TIP_LEAVE_MS);
  };
  return (
    <>
      <ul className={s.taskList}>
        {children}
        {rows.length || loose.length ? <li className={s.taskSplit} aria-hidden /> : read ? <li className={s.sideEmpty}>受け付けた作業はありません。</li> : null}
        {rows.map(({ host, row: r }) => {
          const { sys, tag } = host;
          const { number } = r.task;
          const key = `${sys.machine}/${number}`;
          const down = isCut(host);
          const who = r.only ? `ワーカー ${providerName(r.only.call.provider)}・${r.only.word}` : r.workers.length ? `ワーカー${r.workers.length}人` : "ワーカーなし";
          return [
            <li
              key={key}
              className={`${s.taskRow} ${r.open ? s.taskOpen : ""}`}
              aria-current={isOpen(sel, sys, r.open)}
              data-kind={r.kind}
              data-stalled={r.stalled || undefined}
              data-down={down || undefined}
              aria-label={`${of(tag)}${number}: ${r.title}（${[r.steps, (r.why.who ?? "") + r.why.text, r.stalled ? "止まっているかも" : "", who].filter(Boolean).join("・")}）`}
              onPointerEnter={(e) => enter(key, e)}
              onPointerLeave={leave}
              onPointerDown={hide}
              {...(r.open ? pressable(() => onOpen(sys, r.open!)) : {})}
            >
              <span className={s.taskFace}>
                {r.only ? (
                  <WorkerFace sys={sys} call={r.only.call} lamp={down ? null : r.only.lamp} onFace={onFace} />
                ) : r.workers.length ? (
                  <Icon name="agent" className={s.agentIcon} />
                ) : r.face ? (
                  <Face provider={r.face} className={s.face} />
                ) : (
                  <span className={`${s.face} ${s.faceEmpty}`} aria-hidden />
                )}
              </span>
              <span className={s.taskMain}>
                <span className={s.taskName}>
                  <span className={s.taskId}>{number}:</span> {r.title}
                </span>
                <HostTag name={tag} down={down} />
                {r.steps ? <span className={s.taskSteps}>{r.steps}</span> : null}
                {r.why.text ? (
                  <span className={s.taskWhy} data-warn={r.why.warn || undefined}>
                    {r.why.who ? <Named name={r.why.who} tail={r.why.text} /> : r.why.text}
                  </span>
                ) : null}
              </span>
            </li>,
            ...r.workers.map((w) => <WorkerLine key={`${sys.machine}/${w.call.id}`} host={host} sel={sel} w={w} onOpen={onOpen} onFace={onFace} />),
          ];
        })}
        {loose.map(({ host, w }) => (
          <WorkerLine key={`${host.sys.machine}/${w.call.id}`} host={host} sel={sel} w={w} loose onOpen={onOpen} onFace={onFace} />
        ))}
      </ul>
      <Tip row={rows.find(({ host, row }) => `${host.sys.machine}/${row.task.number}` === tip?.id)?.row ?? null} anchor={tip?.el ?? null} />
    </>
  );
}

/** 欄の枠で切れないように、最前面（popover）に画面の座標で置く。押せない */
function Tip({ row, anchor }: { row: TaskRow | null; anchor: HTMLElement | null }) {
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const p = ref.current;
    if (!p) return;
    if (!row || !anchor?.isConnected) {
      if (p.matches(":popover-open")) p.hidePopover();
      return;
    }
    Object.assign(p.style, { top: "0px", left: "0px", maxHeight: "" });
    if (!p.matches(":popover-open")) p.showPopover();
    const at = tipPlace(anchor.getBoundingClientRect(), { w: p.getBoundingClientRect().width, h: p.scrollHeight }, { w: window.innerWidth, h: window.innerHeight });
    Object.assign(p.style, { top: `${at.top}px`, left: `${at.left}px`, maxHeight: `${at.maxH}px` });
  }, [row, anchor]);
  return (
    <div ref={ref} popover="manual" className={s.taskTip} role="tooltip">
      {row ? (
        <>
          <p className={s.tipTitle}>
            {row.task.number}: {row.title}
          </p>
          <dl className={s.taskTipList}>
            {row.tip.map((x) => (
              <div key={x.label}>
                <dt>{x.label}</dt>
                <dd>{x.text}</dd>
              </div>
            ))}
          </dl>
        </>
      ) : null}
    </div>
  );
}
