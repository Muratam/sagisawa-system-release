/**
 * コマンドの入力と出力。会話のツールの行（Steps.tsx の ToolRow）も、会話の外のコマンドの行（JobRow）も、開いた中身は JobBody で出す。
 * 値は JobSlot から受け取る。会話の行は変わらなければ描き直さないので、引数では渡さない
 */
import { createContext, useCallback, useContext, useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { jobItem } from "./fold.ts";
import { FoldRow } from "./Fold.tsx";
import { asError } from "../core/api.ts";
import { STEP, dropPartial, tailFrom } from "./jobTail.ts";
import { CUT, decodeOutput, gaveUp, jobEnded, stateOf, wasCut } from "../core/model.ts";
import { CallLink, type System } from "./parts.tsx";
import s from "./system.module.css";

const WAIT_MS = 1000;
const DOWN_MS = 5000;

/** down は接続が切れているか、onPick は会話を開く */
export type JobSource = Pick<System["state"], "jobs" | "details" | "tries" | "calls"> & Pick<System, "wantJobs" | "readOutput" | "readSize"> & { down: boolean; onPick: (id: string) => void };
export const JobSlot = createContext<JobSource | null>(null);

/** 開いた行の中身が見えているか（seen）と、一度でも見えたか（ever） */
export function useSeen() {
  const ref = useRef<HTMLDivElement>(null);
  const [seen, setSeen] = useState(false);
  useEffect(() => {
    if (!ref.current) return;
    const io = new IntersectionObserver((es) => setSeen(es[es.length - 1].isIntersecting));
    io.observe(ref.current);
    return () => io.disconnect();
  }, []);
  const [ever, setEver] = useState(false);
  if (seen && !ever) setEver(true);
  return { ref, seen, ever };
}

/** 開いた行の中身。見えてから読み、閉じている間と見えない間は読むのを休む（読んだ分は残す）。origin は起動元も出すか（会話の中では要らない） */
export function JobBody({ number, origin = false }: { number: number; origin?: boolean }) {
  const { ref, seen, ever } = useSeen();
  const src = useContext(JobSlot);
  return (
    <div ref={ref} className={s.job}>
      {ever && src ? <Opened src={src} number={number} active={seen} origin={origin} /> : null}
    </div>
  );
}

function Opened({ src, number, active, origin }: { src: JobSource; number: number; active: boolean; origin: boolean }) {
  const { jobs, details, tries, calls, wantJobs, readOutput, readSize, onPick } = src;
  const key = useId();
  useEffect(() => {
    if (!active) return;
    wantJobs(key, [number]);
    return () => wantJobs(key, []);
  }, [active, key, number, wantJobs]);
  // 出力を読み始める位置。turn は開くたびに変え、前の読み込みと文を捨てる
  const [open, setOpen] = useState({ from: 0, turn: 1 });
  const job = details[number];
  const state = stateOf(number, jobs, details);
  return (
    <>
      {origin && job ? <p className={s.note}>起動元 {job.conversation_id ? <CallLink id={job.conversation_id} calls={calls} onPick={onPick} /> : "ランタイム、または記録なし"}</p> : null}
      <h4>入力</h4>
      {job ? (
        job.command === null ? <p className={s.note}>入力の記録が無い</p> : <pre className={`${s.output} ${s.input}`}>{job.command}</pre>
      ) : tries[number] ? (
        <p className={s.bad} role="alert">
          {gaveUp(tries, number) ? "入力を読めなかった。行を開き直すと、もう一度読む。" : "入力を読めない。もう一度読んでいる。"}
        </p>
      ) : (
        <p className={s.note}>読み込み中…</p>
      )}
      <h4>出力</h4>
      {job && jobEnded(job.state) && !job.size ? (
        <p className={s.note}>{job.size === 0 ? "出力は無い" : "出力は残っていない"}</p>
      ) : (
        <Output key={open.turn} read={readOutput} number={number} active={active} from={open.from} size={job?.size} fresh={state && jobEnded(state) ? null : readSize} onOpen={(from) => setOpen((x) => ({ from, turn: x.turn + 1 }))} />
      )}
    </>
  );
}

/** 会話の外（「システムの異常・未処理」と再起動待ちの帯）のコマンドの 1 行。その場で開く。note は右端の短い文、onOpen は開閉の知らせ（消えるときは閉じたとみなす） */
export function JobRow({ number, note = "", onOpen }: { number: number; note?: string; onOpen?: (number: number, open: boolean) => void }) {
  const src = useContext(JobSlot);
  const job = src?.details[number];
  const brief = src?.jobs[number];
  const state = brief?.state ?? job?.state ?? "running";
  const told = useCallback((open: boolean) => onOpen?.(number, open), [number, onOpen]);
  useEffect(() => () => told(false), [told]);
  // 接続が切れている間は、続いているか分からないので経過を進めない
  return <FoldRow it={jobItem(number, state, job, brief)} who={[wasCut(job) ? CUT : "", note].filter(Boolean).join("・") || null} ticking={state === "running" && !!(job ?? brief)?.started_at && !src?.down} extra={<JobBody number={number} origin />} onOpen={told} />;
}

/** 出すコマンド（numbers）に、開いている行のものを足す。実行が終わるなどして一覧から外れても、開いている間は消さない */
export function useOpenJobs(numbers: readonly number[]) {
  const [open, setOpen] = useState<readonly number[]>([]);
  const onOpen = useCallback((n: number, on: boolean) => setOpen((x) => (x.includes(n) === on ? x : on ? [...x, n] : x.filter((y) => y !== n))), []);
  return { list: [...new Set([...numbers, ...open])].sort((a, b) => a - b), onOpen };
}

/**
 * 出力を from から読み、実行中は続きを待つ。長い文は足すたびに描き直しが重くなるので、STEP ごとにまとめて描き、続きは押して読む。onOpen は読み始める位置を変える。
 * fresh は、実行中なら今の大きさを読む関数（size は行を開いた頃の値なので、末尾へ移るときに読み直す）
 */
export function Output({ read: readOutput, number, active, from, size, fresh, onOpen }: { read: System["readOutput"]; number: number; active: boolean; from: number; size: number | null | undefined; fresh: System["readSize"] | null; onOpen: (from: number) => void }) {
  const [text, setText] = useState("");
  const [state, setState] = useState<"reading" | "more" | "end">("reading");
  const [limit, setLimit] = useState(from + (from ? STEP * 2 : STEP)); // 末尾は、大きさを読んだ後に増えた分も続けて読む
  const [read, setRead] = useState(from);
  const [error, setError] = useState("");
  const at = useRef({ offset: from, text: "", decoder: new TextDecoder() });
  useEffect(() => {
    if (!active) return;
    let stop = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const tick = async () => {
      let wait = 0;
      try {
        const out = await readOutput(number, at.current.offset);
        if (stop) return;
        at.current.text += decodeOutput(at.current.decoder, from && at.current.offset === from ? dropPartial(out) : out);
        at.current.offset = out.next_offset;
        setError("");
        if (!out.more || out.next_offset >= limit) setText(at.current.text);
        if (!out.more && out.returncode !== null) return setState("end");
        if (out.more && out.next_offset >= limit) {
          setRead(out.next_offset);
          return setState("more");
        }
        if (!out.more) wait = WAIT_MS;
      } catch (e) {
        if (stop) return;
        const err = asError(e);
        setText(at.current.text);
        // 結果の残っていないコマンドは、出力の終わりで 409 になる
        if (err.status === 409) return setState("end");
        setError(`出力を読めない（${err.message}）。つなぎ直している。`);
        wait = DOWN_MS;
      }
      timer = setTimeout(tick, wait);
    };
    void tick();
    return () => {
      stop = true;
      clearTimeout(timer);
    };
  }, [active, from, limit, number, readOutput]);
  // 末尾から開いたときと、下の端まで送ってあるときは、増えた文が見えるようにする
  const pre = useRef<HTMLPreElement>(null);
  const stick = useRef(from > 0);
  useLayoutEffect(() => {
    if (stick.current && pre.current) pre.current.scrollTop = pre.current.scrollHeight;
  }, [text]);
  const tail = tailFrom(size, read);
  // 続きを読む。follow なら末尾を見せ、違えば足した文の頭から読めるように今の位置に留める
  const more = (follow: boolean) => {
    stick.current = follow;
    setState("reading");
    setLimit(at.current.offset + STEP);
  };
  const [moving, setMoving] = useState(false);
  const toTail = async () => {
    setMoving(true);
    const to = fresh ? tailFrom(await fresh(number).catch(() => size), read) : tail;
    setMoving(false);
    // 残りが一度に読める長さなら、続きがそのまま末尾になる
    if (to === null) more(true);
    else onOpen(to);
  };
  return (
    <>
      {from ? (
        <div className={s.opsRow}>
          <button type="button" onClick={() => onOpen(0)}>
            先頭から読む
          </button>
        </div>
      ) : null}
      {text ? (
        <pre
          ref={pre}
          className={s.output}
          onScroll={(e) => {
            const el = e.currentTarget;
            stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 8;
          }}
        >
          {text}
        </pre>
      ) : (
        <p className={s.note}>{state === "end" ? "出力は無い" : "出力を待っている…"}</p>
      )}
      {error ? (
        <p className={s.bad} role="alert">
          {error}
        </p>
      ) : null}
      {state === "more" ? (
        <div className={s.opsRow}>
          <button type="button" onClick={() => more(false)}>
            続きを読む
          </button>
          {tail !== null || fresh ? (
            <button type="button" disabled={moving} onClick={() => void toTail()}>
              末尾へ移る
            </button>
          ) : null}
        </div>
      ) : null}
    </>
  );
}
