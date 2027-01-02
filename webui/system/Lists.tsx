/**
 * 右の欄の「チャット」の一番上の段と、その下の一覧: チャット（線の下に、動いている名無し。その下のパートナーは Partners.tsx）か、履歴のチャット。全部のホストの会話を、発言の新しい順に混ぜて並べる。行はリンクで、修飾キー付きなら新しいタブで開ける。
 * 終わった会話は、履歴を出している間だけ全件を読み（wantPast）、見せる数だけを区切る
 */
import { Fragment, useEffect, useRef, useState } from "react";
import { Icon } from "../shared/icons/Icon.tsx";
import { chatWhen } from "./chats.ts";
import type { Call } from "../core/api.ts";
import { archivable, awaitsUser, callName, callState, isAnon, isTalk, providerName, shortName, talkLamp } from "../core/model.ts";
import { Face, Line, canAct, urlOf, whyNot, type Host, type Open, type System } from "./parts.tsx";
import { NEW } from "../core/session.ts";
import { isPast, mixCalls, talkRows } from "./view.ts";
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
 * 会話の行。チャットの下に名無しが続くときは、間に線を引く。右端に一覧から外す・戻すボタンを付ける（外したチャットは履歴に並び、名無しは並ばない）。押した行はしばらくその場に残し、ボタンだけを替える（いつまでかは useMoved）。
 * 動いている会話は、アイコンから設定の面を開ける。sel は会話を開いているホスト
 */
function Calls({ rows, sel, empty, moved, onMove, onOpen, onFace }: { rows: readonly Row[]; sel: System | null; empty: string; moved: readonly string[]; onMove: (key: string) => void; onOpen: Open; onFace: OnFace }) {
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
        const title = c.title || "";
        const when = chatWhen(c.updated_at, now);
        const act = c.archived ? `${c.id} をチャットの一覧に戻す` : isAnon(c) ? `${c.id} を一覧から外す` : `${c.id} を履歴に送る`;
        return (
          <Fragment key={key}>
            {i > 0 && i === split ? <li className={s.taskSplit} aria-hidden /> : null}
            <li className={s.rowItem} data-moved={moved.includes(key) || undefined} data-shelf>
              <Line
                face={<Face provider={c.provider} className={s.rowIcon} />}
                lamp={talkLamp(c, sys.state.status, lamp)}
                id={shortName(c)}
                name={title}
                host={host}
                when={when}
                dim={!title}
                current={sel === sys && picked === c.id}
                label={[callName(c), providerName(c.provider), c.running || lamp ? word : "", awaitsUser(c, sys.state.status) ? "ユーザーの対応待ち" : "", title, when].filter(Boolean).join("・")}
                href={urlOf(sys, c.id)}
                onClick={() => onOpen(sys, c.id)}
              />
              {c.running ? <button type="button" className={s.rowFaceBtn} aria-label={`${shortName(c)} の設定`} title="設定" onClick={(e) => onFace(e.currentTarget, sys, c.id)} /> : null}
              {archivable(c) ? (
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
 * この一覧で外した・戻した会話（行の key）。一覧を出し直すと忘れ、行は印に従う。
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
const Unread = ({ hosts, read }: { hosts: readonly Host[]; read: (h: Host) => boolean }) =>
  hosts.map((host) => ({ ...host, done: read(host) })).map(({ sys, name, done }) =>
    done ? null : (
      <p key={sys.machine} className={s.listNote}>
        {hosts.length > 1 ? `${name} は` : ""}
        {sys.state.error ? "読めていない" : "読み込み中…"}
      </p>
    ),
  );

/** 全部のホストを読むまでは、「無い」と言わない */
const emptyOf = (hosts: readonly Host[], read: (h: Host) => boolean, text: string) => (hosts.every(read) ? text : "");
export const readNow = (h: Host) => !!h.sys.state.status;
const readPast = (h: Host) => h.sys.state.past;

export type ListProps = { hosts: readonly Host[]; sel: System | null; onOpen: Open; onFace: OnFace };

/** 新しいチャットを開くホスト。開いているか書きかけがあればそこ、無ければこのホスト */
const newHost = (hosts: readonly Host[], sel: System | null): System | undefined =>
  sel?.state.picked === NEW ? sel : (hosts.find(({ sys }) => sys.state.drafts[NEW]?.trim() || sys.attached.some((x) => x.to === NEW)) ?? hosts[0])?.sys;

/** チャットの欄の一番上の段。履歴のボタンは、past（下の一覧が履歴か）を切り替える。新しいチャットを開くと、一覧に見えるように履歴から戻す */
export function ChatHead({ hosts, sel, past, onPast, onOpen, ref }: Pick<ListProps, "hosts" | "sel" | "onOpen"> & { ref: React.Ref<HTMLDivElement>; past: boolean; onPast: (past: boolean) => void }) {
  const to = newHost(hosts, sel);
  const act = past ? "チャットの一覧に戻る" : "履歴";
  const start = () => {
    if (!to) return;
    onPast(false);
    onOpen(to, NEW);
  };
  return (
    <div ref={ref} className={s.chatHead}>
      <button type="button" className={s.newBtn} aria-current={sel?.state.picked === NEW ? "page" : undefined} disabled={!to?.state.status || to.state.acting === NEW} onClick={start}>
        <Icon name="plus" className={s.newIcon} />
        新しいチャット
      </button>
      <button type="button" className={s.pastBtn} data-on={past || undefined} aria-label={act} title={act} onClick={() => onPast(!past)}>
        <Icon name="history" className={s.newIcon} />
      </button>
    </div>
  );
}

export function Asks({ hosts, sel, onOpen, onFace }: ListProps) {
  const { moved, onMove } = useMoved(sel?.state.picked ? `${sel.machine}/${sel.state.picked}` : null);
  const rows = talkRows(hosts, (x) => moved.includes(keyOf(x)), openIn(sel));
  return (
    <nav className={s.list} aria-label="チャットのリスト">
      <Unread hosts={hosts} read={readNow} />
      <Calls rows={rows} sel={sel} empty={emptyOf(hosts, readNow, "チャットは無い")} moved={moved} onMove={onMove} onOpen={onOpen} onFace={onFace} />
    </nav>
  );
}

/** 出している間、そのホストの全部の会話を読む。描くものは無い */
function ReadPast({ sys: { wantPast } }: { sys: System }) {
  useEffect(() => {
    wantPast(true);
    return () => wantPast(false);
  }, [wantPast]);
  return null;
}

/** 履歴: 終わったチャットと、履歴に送ったチャット */
export function Past({ hosts, sel, onOpen, onFace }: ListProps) {
  const { moved, onMove } = useMoved();
  const rows = mixCalls(hosts.filter(readPast), (c) => isTalk(c) && !isAnon(c)).filter((x) => isPast(x.call) || moved.includes(keyOf(x)));
  return (
    <nav className={s.list} aria-label="履歴のリスト">
      {hosts.map(({ sys }) => (
        <ReadPast key={sys.machine} sys={sys} />
      ))}
      <Unread hosts={hosts} read={readPast} />
      <Calls rows={rows} sel={sel} empty={emptyOf(hosts, readPast, "履歴にチャットは無い")} moved={moved} onMove={onMove} onOpen={onOpen} onFace={onFace} />
    </nav>
  );
}
