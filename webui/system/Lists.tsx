/**
 * 右の欄の一覧: チャット（線の下に、動いている名無し。その下のパートナーは Partners.tsx）、作業中の履歴（チャット・統括・ワーカー・名無し）。全部のホストの会話を、発言の新しい順に混ぜて並べる。行はリンクで、修飾キー付きなら新しいタブで開ける。
 * 終わった会話は、履歴を開いている間だけ全件を読み（wantPast）、見せる数だけを区切る
 */
import { Fragment, useEffect, useId, useRef, useState } from "react";
import { Tabs } from "../shared/components/Tabs.tsx";
import { Icon } from "../shared/icons/Icon.tsx";
import { chatWhen } from "./chats.ts";
import type { Call } from "../core/api.ts";
import { archivable, awaitsUser, callName, callState, isAnon, isPartner, isWorker, partnerOf, providerName, shortName, talkLamp } from "../core/model.ts";
import { Face, Line, canAct, urlOf, whyNot, type Host, type Open, type System } from "./parts.tsx";
import { NEW } from "../core/session.ts";
import { mixCalls, talkRows } from "./view.ts";
import s from "./system.module.css";

type OnFace = (el: HTMLElement, sys: System, id: string) => void;
type Row = { host: Host; call: Call };
/** 行の key。番号はホストごとに重なる */
const keyOf = ({ host, call }: Row) => `${host.sys.machine}/${call.id}`;

const PAGE = 30;

/** 今の時刻。日付が変わったら時刻の形も変わるように、1 分ごとに替える */
export function useMinute(): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), 60_000);
    return () => window.clearInterval(id);
  }, []);
  return now;
}

/** 続きは、下まで来たら足す（読めない環境ではボタンで） */
function Rows<T>({ items, empty, children }: { items: readonly T[]; empty: string; children: (x: T, i: number) => React.ReactNode }) {
  const [count, setCount] = useState(PAGE);
  const end = useRef<HTMLLIElement>(null);
  const shown = items.slice(0, count);
  const left = items.length - shown.length;
  useEffect(() => {
    if (left <= 0 || !end.current) return;
    const io = new IntersectionObserver((es) => es.some((e) => e.isIntersecting) && setCount((n) => n + PAGE), { rootMargin: "200px" });
    io.observe(end.current);
    return () => io.disconnect();
  }, [left]);
  if (!items.length) return empty ? <p className={s.listNote}>{empty}</p> : null;
  return (
    <ul className={s.rows}>
      {shown.map(children)}
      {left > 0 ? (
        <li ref={end} className={s.moreRow}>
          <button type="button" className={s.moreBtn} onClick={() => setCount(count + PAGE)}>
            続きを読む（残り {left} 件）
          </button>
        </li>
      ) : null}
    </ul>
  );
}

/**
 * 会話の行。チャットの下に名無しが続くときは、間に線を引く。onMove があれば履歴に送る・チャットに戻すボタンを付ける。押した行はしばらくその場に残し、ボタンだけを替える（いつまでかは useMoved）。
 * 動いている会話は、アイコンから設定の面を開ける。sel は会話を開いているホスト
 */
export function Calls({ rows, sel, empty, moved, onMove, onOpen, onFace }: { rows: readonly Row[]; sel: System | null; empty: string; moved?: readonly string[]; onMove?: (key: string) => void; onOpen: Open; onFace: OnFace }) {
  const now = useMinute();
  const split = rows.findIndex((x) => isAnon(x.call));
  return (
    <Rows items={rows} empty={empty}>
      {(row, i) => {
        const { host, call: c } = row;
        const { sys } = host;
        const { picked, acting } = sys.state;
        const key = keyOf(row);
        const { word, lamp } = callState(c);
        const title = c.task?.title || c.title || (isPartner(c) ? (partnerOf(c, sys.state.status)?.name ?? c.number) : "");
        const when = chatWhen(c.updated_at, now);
        const act = c.archived ? `${c.number} をチャットの一覧に戻す` : `${c.number} を履歴に送る`;
        return (
          <Fragment key={key}>
            {i > 0 && i === split ? <li className={s.taskSplit} aria-hidden /> : null}
            <li className={s.rowItem} data-moved={moved?.includes(key) || undefined} data-shelf={!!onMove || undefined}>
              <Line
                face={<Face provider={c.provider} className={s.rowIcon} />}
                lamp={talkLamp(c, sys.state.status, lamp)}
                id={shortName(c)}
                name={title || (isWorker(c) ? c.id : "")}
                host={host}
                when={when}
                dim={!title}
                current={sel === sys && picked === c.id}
                label={[callName(c), providerName(c.provider), c.running || lamp ? word : "", awaitsUser(c, sys.state.status) ? "本人の対応待ち" : "", title, when].filter(Boolean).join("・")}
                href={urlOf(sys, c.id)}
                onClick={() => onOpen(sys, c.id)}
              />
              {c.running ? <button type="button" className={s.rowFaceBtn} aria-label={`${shortName(c)} の設定`} title="設定" onClick={(e) => onFace(e.currentTarget, sys, c.id)} /> : null}
              {onMove && archivable(c) ? (
                <button type="button" className={s.shelve} aria-label={act} title={whyNot(sys) ?? act} disabled={!canAct(sys) || acting !== null} onClick={() => {
                    onMove(key);
                    void sys.archive(c.id, !c.archived);
                  }}>
                  <Icon name={c.archived ? "undo" : "trash"} className={s.shelfIcon} />
                </button>
              ) : null}
            </li>
          </Fragment>
        );
      }}
    </Rows>
  );
}

/** 左に開いている行か。sel は会話を開いているホスト */
const openIn = (sel: System | null) => ({ host, call }: Row) => sel === host.sys && sel.state.picked === call.id;

/**
 * この一覧で履歴に送った・戻したチャット（行の key）。一覧を出し直すと忘れ、行は印に従う。
 * at（開いている会話の key）を渡すと、別の会話に替わったときにも忘れる。新しく開いた会話の行だけは、開いている間残す
 */
function useMoved(at: string | null = null) {
  const [moved, setMoved] = useState<readonly string[]>([]);
  const seen = useRef(at);
  useEffect(() => {
    if (!at || at === seen.current) return;
    // 別のホストの会話を開くと、そのホストで前に開いていた会話が一瞬 at に入る。落ち着いてから決める
    const timer = setTimeout(() => {
      seen.current = at;
      setMoved((x) => x.filter((key) => key === at));
    });
    return () => clearTimeout(timer);
  }, [at]);
  return { moved, onMove: (key: string) => setMoved((x) => (x.includes(key) ? x : [...x, key])) };
}

/** その一覧をまだ読めていないホスト。ほかのホストの行は、待たずに出す */
export const Unread = ({ hosts, read }: { hosts: readonly Host[]; read: (h: Host) => boolean }) =>
  hosts.map((host) => ({ ...host, done: read(host) })).map(({ sys, name, done }) =>
    done ? null : (
      <p key={sys.machine} className={s.listNote}>
        {hosts.length > 1 ? `${name} は` : ""}
        {sys.state.error ? "読めていない" : "読み込み中…"}
      </p>
    ),
  );

/** 全部のホストを読むまでは、「無い」と言わない */
export const emptyOf = (hosts: readonly Host[], read: (h: Host) => boolean, text: string) => (hosts.every(read) ? text : "");
export const readNow = (h: Host) => !!h.sys.state.status;
const readPast = (h: Host) => h.sys.state.past;

export type ListProps = { hosts: readonly Host[]; sel: System | null; onOpen: Open; onFace: OnFace };

/** 新しいチャットを開くホスト。開いているか書きかけがあればそこ、無ければこのホスト */
const newHost = (hosts: readonly Host[], sel: System | null): System | undefined =>
  sel?.state.picked === NEW ? sel : (hosts.find(({ sys }) => sys.state.drafts[NEW]?.trim() || sys.attached.some((x) => x.to === NEW)) ?? hosts[0])?.sys;

export function Asks({ hosts, sel, onOpen, onFace }: ListProps) {
  const { moved, onMove } = useMoved(sel?.state.picked ? `${sel.machine}/${sel.state.picked}` : null);
  const to = newHost(hosts, sel);
  const rows = talkRows(hosts, (x) => moved.includes(keyOf(x)), openIn(sel)).now;
  return (
    <nav className={s.list} aria-label="チャットのリスト">
      <button type="button" className={s.newBtn} aria-current={sel?.state.picked === NEW ? "page" : undefined} disabled={!to?.state.status || to.state.acting === NEW} onClick={() => to && onOpen(to, NEW)}>
        <Icon name="plus" className={s.newIcon} />
        新しいチャット
      </button>
      <Unread hosts={hosts} read={readNow} />
      <Calls rows={rows} sel={sel} empty={emptyOf(hosts, readNow, "チャットは無い")} moved={moved} onMove={onMove} onOpen={onOpen} onFace={onFace} />
    </nav>
  );
}

export const PAST_TABS = [
  { id: "chat", label: "チャット", empty: "履歴にチャットは無い" },
  { id: "supervisor", label: "統括", empty: "過去の会話は無い" },
  { id: "worker", label: "ワーカー", empty: "残っている会話は無い" },
  { id: "anonymous", label: "名無し", empty: "履歴に名無しの会話は無い" },
] as const;
export type PastTab = (typeof PAST_TABS)[number]["id"];

/** 履歴の 1 つの項目の一覧。チャットと名無しには、戻す・送るボタンが付く（archivable） */
function PastList({ hosts, sel, tab, onOpen, onFace }: ListProps & { tab: PastTab }) {
  const { moved, onMove } = useMoved();
  const { label, empty } = PAST_TABS.find((x) => x.id === tab)!;
  const talk = tab === "chat" || tab === "anonymous";
  const ready = hosts.filter(readPast);
  const rows = talk ? talkRows(ready, (x) => moved.includes(keyOf(x)), openIn(sel))[tab] : mixCalls(ready, (c) => !c.running && (tab === "supervisor" ? c.role === "supervisor" : isWorker(c)));
  return (
    <nav className={s.list} aria-label={`${label}の履歴のリスト`}>
      <Unread hosts={hosts} read={readPast} />
      <Calls rows={rows} sel={sel} empty={emptyOf(hosts, readPast, empty)} moved={talk ? moved : undefined} onMove={talk ? onMove : undefined} onOpen={onOpen} onFace={onFace} />
    </nav>
  );
}

/** 出している間、そのホストの全部の会話を読む。描くものは無い */
export function ReadPast({ sys }: { sys: System }) {
  const { wantPast } = sys;
  const key = useId();
  useEffect(() => {
    wantPast(key, true);
    return () => wantPast(key, false);
  }, [key, wantPast]);
  return null;
}

export function Past({ tab, onTab, ...list }: ListProps & { tab: PastTab; onTab: (x: PastTab) => void }) {
  return (
    <Tabs className={s.pastTabs} label="作業中の履歴の切り替え" tabs={PAST_TABS} selected={tab} onChange={onTab}>
      {list.hosts.map(({ sys }) => (
        <ReadPast key={sys.machine} sys={sys} />
      ))}
      <PastList key={tab} {...list} tab={tab} />
    </Tabs>
  );
}
