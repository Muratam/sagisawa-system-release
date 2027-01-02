/**
 * 右の欄。中身は 3 つで、つまみ（チャット・作業中・PC 操作）で選ぶ。
 * - 作業中: このホストの使用量（Usage.tsx）、全部のホストの統括とタスクの 1 つの並び（Rows.tsx）、全部のホストの知らせ（確認が要るもの、システムの異常・未処理）
 * - チャット: 一番上の段（Lists.tsx の ChatHead）の下に、チャット（Asks）とパートナー（Partners.tsx）か、履歴（Past）。どれもホストを分けずに混ぜる
 * - PC 操作: Pc.tsx
 */
import { use, useCallback, useLayoutEffect, useRef, useState } from "react";
import { Icon, type IconName } from "../shared/icons/Icon.tsx";
import type { SidePane } from "./side.ts";
import { noticesOf, turnsOf, type marksOf } from "../core/model.ts";
import { Asks, ChatHead, Past, useMinute, type ListProps } from "./Lists.tsx";
import { Partners } from "./Partners.tsx";
import { PcPane, type OnView } from "./Pc.tsx";
import { ModelSheet, type SheetAt } from "./ModelSheet.tsx";
import { MeContext, pressable, type Host, type Open, type System } from "./parts.tsx";
import { Heads, TaskRows } from "./Rows.tsx";
import { Usage } from "./Usage.tsx";
import { NOTICES, TURNS } from "../core/session.ts";
import { jobsOf, looseRows, mixTasks, taskRows,  } from "./view.ts";
import s from "./system.module.css";

type OnFace = (el: HTMLElement, sys: System, id: string) => void;

export const SIDE_ID = "system-side";
const PANE_LABEL: Readonly<Record<SidePane, string>> = { ask: "チャット", work: "作業中", pc: "PC操作" };
const KNOBS: readonly { knob: SidePane; icon: IconName; label: string }[] = [
  { knob: "ask", icon: "chats", label: "チャット" },
  { knob: "work", icon: "team", label: "作業中（今の統括・ワーカー・タスク）" },
  { knob: "pc", icon: "monitor", label: "PC操作" },
];

/** narrow は重ねる欄か、open はその開閉（並べて置くときはいつも真）、mine は左の会話がどのつまみのものか（狭い幅で選択中にする。PC 操作を開いている間は、そちらを選択中にする）、alert は作業中のつまみの異常の文、marks はつまみの印。作業中の印は、その欄を出していないときだけ付ける（ほかの印は、一覧を出していても付ける） */
export function Knobs({ pane, narrow, open, mine, alert, marks, onPress }: { pane: SidePane; narrow: boolean; open: boolean; mine: SidePane; alert: string; marks: ReturnType<typeof marksOf>; onPress: (k: SidePane) => void }) {
  return (
    <div className={s.knobs} data-over={narrow || undefined}>
      {KNOBS.map((k) => {
        const shown = open && pane === k.knob;
        const on = narrow && !(open && pane === "pc") ? mine === k.knob : shown;
        const lamp = k.knob === "work" && shown ? null : marks[k.knob];
        const mark = lamp === "bad" ? "（異常あり）" : lamp ? "（ユーザーの対応待ちあり）" : "";
        const verb = shown ? (narrow ? "（もう一度で閉じる）" : "") : !narrow || k.knob === "pc" ? "を開く" : open ? "（切り替える）" : on ? "（もう一度で開く）" : "（会話を移す）";
        return (
          <button key={k.knob} type="button" className={s.knob} data-on={on || undefined} aria-controls={SIDE_ID} aria-expanded={shown} aria-label={`${k.label}${mark}`} title={`${k.label}${verb}${k.knob === "work" && lamp === "bad" ? `（${alert}）` : mark}`} onClick={() => onPress(k.knob)}>
            <Icon name={k.icon} className={s.knobIcon} />
            {mark ? <i className={s.knobAlert} data-lamp={lamp} aria-hidden /> : null}
          </button>
        );
      })}
    </div>
  );
}

/** hosts は全部のホスト（先頭がこのホスト）、sel は会話を開いているホスト、active はタブを出しているか、open は欄が見えているか */
export function Side({ hosts, sel, pane, active, narrow, open, onOpen, onView, ref }: { hosts: readonly Host[]; sel: System | null; pane: SidePane; active: boolean; narrow: boolean; open: boolean; onOpen: Open; onView: OnView; ref: React.Ref<HTMLElement> }) {
  const [face, setFace] = useState<SheetAt | null>(null);
  const onFace = useCallback<OnFace>((el, sys, id) => {
    setFace({ el, machine: sys.machine, id });
    sys.peek(id);
  }, []);
  const faced = hosts.find((h) => h.sys.machine === face?.machine)?.sys ?? hosts[0]?.sys;
  const list = { hosts, sel, onOpen, onFace };
  return (
    <aside ref={ref} id={SIDE_ID} className={s.side} data-over={narrow || undefined} inert={!open} aria-label={PANE_LABEL[pane]}>
      <div className={s.sideBody} hidden={pane !== "work"}>
        <Work {...list} on={active && open && pane === "work"} />
      </div>
      {pane === "work" ? null : (
        <div className={s.sideBody}>
          {pane === "ask" ? (
            <Chats {...list} />
          ) : (
            <PcPane hosts={hosts} opened={sel?.state.picked ?? null} onView={onView} onSettings={(id) => onOpen(sel ?? hosts[0].sys, id)} />
          )}
        </div>
      )}
      {faced ? (
        <ModelSheet
          sys={faced}
          at={face}
          onClose={() => {
            setFace(null);
            faced.peek(null);
          }}
        />
      ) : null}
    </aside>
  );
}

/** 履歴を出しているかは保存せず、別の欄に移ると普段の一覧に戻る */
function Chats(list: ListProps) {
  const [past, setPast] = useState(false);
  const head = useRef<HTMLDivElement>(null);
  // 替わった一覧は先頭から見せる
  useLayoutEffect(() => {
    head.current?.parentElement?.scrollTo(0, 0);
  }, [past]);
  return (
    <>
      <ChatHead {...list} ref={head} past={past} onPast={setPast} />
      {past ? (
        <Past {...list} />
      ) : (
        <>
          <Asks {...list} />
          <Partners {...list} />
        </>
      )}
    </>
  );
}

function Work({ hosts, sel, on, onOpen, onFace }: { hosts: readonly Host[]; sel: System | null; on: boolean; onOpen: Open; onFace: OnFace }) {
  const now = useMinute();
  const user = use(MeContext).name;
  const own = hosts.find((h) => !h.sys.machine)?.sys.state;
  const lists = hosts.map((host) => {
    const { calls, tasks, jobs } = host.sys.state;
    const busy = jobsOf(jobs);
    const input = { calls, tasks, busy, now, user };
    return { host, busy, rows: taskRows(input), loose: looseRows(input) };
  });
  return (
    <>
      <Usage on={on} instance={own?.status?.instance ?? ""} down={!!own?.error} />
      <section className={s.sect} aria-label="統括とタスク">
        <TaskRows rows={mixTasks(lists)} loose={lists.flatMap(({ host, loose }) => loose.map((w) => ({ host, w })))} sel={sel} read={hosts.every((h) => h.sys.state.status)} onOpen={onOpen} onFace={onFace}>
          {lists.map(({ host, busy }) => (
            <Heads key={host.sys.machine} host={host} sel={sel} busy={busy} onOpen={onOpen} onFace={onFace} />
          ))}
        </TaskRows>
      </section>
      <Boards hosts={hosts} sel={sel} onOpen={onOpen} />
    </>
  );
}

/**
 * 一番下の知らせ: 確認が要るもの（ユーザーの対応待ち）と、システムの異常・未処理。全部のホストの分を合わせた件数を出し、押すと一覧（NoticePane.tsx）を開く。無ければ出さない。
 * 確認が要るものは、切れているホストの分も前回の内容で数える。システムの異常・未処理は、今のことが分かるホストの分だけを数える
 */
function Boards({ hosts, sel, onOpen }: { hosts: readonly Host[]; sel: System | null; onOpen: Open }) {
  const at = sel ?? hosts[0]?.sys;
  if (!at) return null;
  const turns = hosts.reduce((n, { sys }) => n + turnsOf(sys.state).count, 0);
  const known = hosts.flatMap(({ sys }) => noticesOf(sys.state) ?? []);
  const count = known.reduce((n, x) => n + x.count, 0);
  const alert = known.some((x) => x.alerts.length || x.reports.length);
  const rows: { id: string; icon: IconName; name: string; word: string; tone?: string }[] = [
    { id: TURNS, icon: "bell", name: "確認が要るもの", word: turns ? `${turns} 件` : "", tone: "ask" },
    { id: NOTICES, icon: "chip", name: "システムの異常・未処理", word: count ? `${count} 件` : known.some((x) => x.unsure) ? "未確認あり" : "", tone: alert ? "bad" : undefined },
  ];
  const shown = rows.filter((x) => x.word);
  if (!shown.length) return null;
  return (
    <section className={s.sect} aria-label="知らせ">
      {shown.map((x) => (
        <div key={x.id} className={`${s.taskRow} ${s.taskOpen} ${s.board}`} data-tone={x.tone} aria-current={sel?.state.picked === x.id || undefined} {...pressable(() => onOpen(at, x.id))}>
          <Icon name={x.icon} className={s.agentIcon} />
          <span className={s.taskName}>{x.name}</span>
          <span className={s.boardCount}>{x.word}</span>
        </div>
      ))}
    </section>
  );
}
