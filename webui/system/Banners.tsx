/** 会話の上に出す、接続とランタイムの状態の帯 */
import { useEffect, useState } from "react";
import { hhmm } from "../core/format.ts";
import { JobRow, useOpenJobs } from "./Job.tsx";
import { restartWait } from "../core/model.ts";
import type { System } from "./parts.tsx";
import s from "./system.module.css";

const NONE: readonly number[] = [];
/** 再起動の前に終わるのを待っているコマンドの詳細を頼むときの名前（wantJobs） */
const WAITING = "waiting";

/** 再起動待ちを知らせるまでの時間。短い再起動では、本文を動かさない */
const WAIT_NOTE_MS = 5000;

/** 再起動待ちの帯を出すか。続いているのを確かめてから出す。待つ間に切れたら新しくは出さず、出ていたものは残す */
function useLongWait(waiting: boolean, down: boolean): boolean {
  const [long, setLong] = useState(false);
  if (!waiting && long) setLong(false);
  useEffect(() => {
    if (!waiting || down) return;
    const timer = setTimeout(() => setLong(true), WAIT_NOTE_MS);
    return () => clearTimeout(timer);
  }, [waiting, down]);
  return waiting && long;
}

/** 接続とランタイムの状態の知らせ（問題があるときだけ）。前回の内容を出している間の切断は、長く続いたときに出す（state の cut） */
export function Notices({ sys, onPick }: { sys: System; onPick: (id: string) => void }) {
  const { state, sync, wantJobs } = sys;
  const { error, status } = state;
  const wait = restartWait(status, state.jobs);
  const reserved = hhmm(wait?.at);
  const waits = useOpenJobs(wait?.jobs ?? NONE);
  const waiting = wait?.jobs.join() ?? "";
  const long = useLongWait(!!wait, !!error);
  useEffect(() => {
    if (!waiting) return;
    wantJobs(WAITING, waiting.split(",").map(Number));
    return () => wantJobs(WAITING, []);
  }, [waiting, wantJobs]);
  // 前の統括に送って届いたか分からない文は、移した先の表からは見えない
  const stray = state.onLead ? state.calls.filter((c) => c.role === "supervisor" && c.id !== state.lead && state.sending[c.id]?.state === "unknown") : [];
  return (
    <>
      {error && (error.relogin || !status || state.cut) ? (
        <div className={`${s.banner} ${s.bannerBad}`} role="alert">
          <p>
            {error.relogin
              ? "ログインが切れた。書きかけの文をコピーしてから再読み込みする。"
              : status
                ? `${sys.machine && `${sys.machine} との`}接続が切れている（${error.message}）。前回の内容を表示中。つながるまで送信などの操作はできない。`
              : sys.machine && error.status !== 403
                ? `${sys.machine} を開けない（${error.message}）。つながると自動で開く。`
              : error.status === 403
                ? "本人だけが見られる。「見る役」を使っている場合は解除してからつなぎ直す。"
                : error.status === 503
                  ? `ランタイムに接続できない（${error.message}）。この画面からは起動できない。`
                  : `会話を読めない（${error.message}）。ランタイムが動いているか確認する。`}
          </p>
          {error.relogin ? (
            <button type="button" onClick={() => location.reload()}>
              再読み込み
            </button>
          ) : (
            <button type="button" onClick={() => void sync()}>
              今すぐつなぎ直す
            </button>
          )}
        </div>
      ) : null}
      {wait && long ? (
        <div className={s.banner} role="status">
          <p>
            {reserved ? `${reserved} に再起動を予約した。` : null}
            {wait.jobs.length ? "次の" : "実行中の"}コマンドが終わると再起動する。それまでは送信などの操作ができない。
          </p>
          {waits.list.length ? (
            <ul className={`${s.jobList} ${s.bannerJobs}`}>
              {waits.list.map((n) => (
                <li key={n}>
                  <JobRow number={n} onOpen={waits.onOpen} />
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}
      {stray.map((c) => (
        <div key={c.id} className={s.banner} role="status">
          <p>前の統括 {c.number} に送った文が届いたか不明。</p>
          <button type="button" onClick={() => onPick(c.id)}>
            {c.number} を開いて確認
          </button>
        </div>
      ))}
    </>
  );
}
