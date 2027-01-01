/**
 * 1 つの発言への返答の経過（途中の文・ツール・返答中の追加指示）。ツールの行はほかの畳んだ行と同じ部品（FoldRow）で出す。
 * 終わった返答の経過も畳まず、見える所まで来たときに読む。返答を閉じた後に届いた文は Talk の Row が返答の後に出す
 */
import { memo, useContext, useEffect, useId, useRef } from "react";
import { tookText, toolItem } from "./fold.ts";
import { FoldRow } from "./Fold.tsx";
import type { Message, Progress, Step } from "../core/api.ts";
import { Answer, UserBubble } from "./Bubbles.tsx";
import { DetailBody, HiddenTools } from "./Detail.tsx";
import { JobBody, JobSlot } from "./Job.tsx";
import { CUT, stateOf, wasCut, type Jobs } from "../core/model.ts";
import s from "./system.module.css";

const STEER = { running: "伝えている", done: "返答中に追加", failed: "返答中に追加", unknown: "返答中に追加" } as const;

/** message は返答している発言の番号 */
type Common = { message: number; provider: string; jobs: Jobs; onReuse?: (text: string) => void };

/** 終わったコマンドの様子は経過だけでは分からないので、詳細を読む: 裏のコマンド（結果とかかった時間）、強制終了（-9。再起動で止めたか）、終了コードの無い失敗（起動の失敗か） */
function ToolRow({ x, message, jobs }: { x: Step; message: number; jobs: Jobs }) {
  const src = useContext(JobSlot);
  const key = useId();
  const wantJobs = src?.wantJobs;
  const n = x.job_id;
  const ask = n !== null && !jobs[n] && (x.returncode === null ? x.background || x.state === "failed" : x.returncode === -9);
  useEffect(() => {
    if (!ask || !wantJobs) return;
    wantJobs(key, [n]);
    return () => wantJobs(key, []);
  }, [ask, key, n, wantJobs]);
  const job = n === null ? undefined : src?.details[n];
  const cut = ask && wasCut(job);
  const it = toolItem(x, String(x.id), n === null ? undefined : stateOf(n, jobs, src?.details ?? {}), cut);
  const extra = n !== null ? <JobBody number={n} /> : x.detail ? <DetailBody message={message} step={x.id} /> : null;
  return <FoldRow it={it} who={cut ? CUT : null} working ticking={x.state === "running" || it.bg?.state === "run"} took={tookText(x, job)} extra={extra} />;
}

const StepRow = memo(
  function StepRow({ x, message, provider, jobs, onReuse }: { x: Step } & Common) {
    if (x.kind === "tool") return <ToolRow x={x} message={message} jobs={jobs} />;
    if (x.kind === "text") return <Answer text={x.text} provider={provider} at={x.at} note={x.state === "done" ? "" : "途中まで"} />;
    return (
      <>
        <UserBubble text={x.text} at={x.at} waiting={x.state !== "done"} note={STEER[x.state]} />
        {x.state === "failed" ? (
          <p className={s.failedRow}>
            伝わらなかった
            {onReuse ? (
              <button type="button" className={s.link} onClick={() => onReuse(x.text)}>
                入力欄に戻す
              </button>
            ) : null}
          </p>
        ) : x.state === "unknown" ? (
          <p className={`${s.failedRow} ${s.unknownRow}`}>伝わったか不明</p>
        ) : null}
      </>
    );
  },
  (a, b) => a.x === b.x && a.message === b.message && a.provider === b.provider && (a.jobs === b.jobs || a.x.job_id === null) && !a.onReuse === !b.onReuse,
);

function List({ p, ...rest }: { p: Progress } & Common) {
  const gone = p.omitted_count - p.hidden_count;
  return (
    <>
      {p.steps.map((x) => (x.kind === "late" ? null : <StepRow key={x.id} x={x} {...rest} />))}
      {p.hidden_count ? <HiddenTools message={rest.message} count={p.hidden_count} /> : null}
      {gone > 0 ? <p className={s.note}>ほか {gone} 件は残っていない</p> : null}
    </>
  );
}

/** まだ読んでいない経過の場所。見える所まで来たら読む */
function Gate({ count, onOpen }: { count: number; onOpen: () => void }) {
  const ref = useRef<HTMLButtonElement>(null);
  const run = useRef(onOpen);
  useEffect(() => {
    run.current = onOpen;
  });
  useEffect(() => {
    if (!ref.current) return;
    const io = new IntersectionObserver((es) => {
      if (!es.some((e) => e.isIntersecting)) return;
      io.disconnect();
      run.current();
    }, { rootMargin: "400px" });
    io.observe(ref.current);
    return () => io.disconnect();
  }, []);
  return (
    <button ref={ref} type="button" className={s.gate} data-gate onClick={onOpen}>
      途中の {count} 件を読む
    </button>
  );
}

/** p は読んだ経過（まだなら undefined）。onOpen は終わった返答の経過を読む。draft は生成途中の文をここに出すか。 */
export function Steps({ m, p, onOpen, draft, ...rest }: { m: Message; p: Progress | undefined; onOpen?: (message: number) => void; draft: boolean } & Omit<Common, "message">) {
  if (p)
    return (
      <>
        <List p={p} message={m.id} {...rest} />
        {/* 短い間隔で伸びるので、読み上げない。終わった文は経過か返答として読み上げる */}
        {draft && m.status === "pending" && p.draft.trim() ? (
          <div aria-live="off">
            <Answer text={p.draft} provider={rest.provider} draft />
          </div>
        ) : null}
      </>
    );
  return m.status !== "pending" && m.step_count && onOpen ? <Gate count={m.step_count} onOpen={() => onOpen(m.id)} /> : null;
}
