/** 右の欄の行に出す形（DOM と通信に触らない）。値は API のもの（model.ts の判定）だけから決め、会話の数だけ読み直さない */
import { stepWord, waitWord } from "./side.ts";
import type { Call, Settings, Task } from "../core/api.ts";
import { callState, isAnon, isCancelled, isTalk, isWorker, nowContext, nowModelName, providerName, questionOf, questionTarget, stageWord, taskState, taskTitle, waitsFor, workersOf, type Ctx, type Jobs, type Lamp } from "../core/model.ts";

/** 会話ごとの、実行中のコマンドの数（起動元が分かっているものだけ） */
export function jobsOf(jobs: Jobs): Readonly<Record<string, number>> {
  const out: Record<string, number> = {};
  for (const { state, conversation_id: id } of Object.values(jobs)) if (state === "running" && id) out[id] = (out[id] ?? 0) + 1;
  return out;
}

/** タスクの行の色分け。user はユーザーの答えを待つもの、review は確認・マージ・配信か、担当の統括が見る番の報告 */
export type Kind = "user" | "running" | "review" | "waiting";
const RANK: Readonly<Record<Kind, number>> = { user: 0, running: 1, review: 2, waiting: 3 };
export function kindOf(t: Task): Kind {
  if (questionTarget(t) === "user") return "user";
  if (t.report && !t.reopened) return "review";
  const { stage } = t.work;
  if (stage === "reviewing" || stage === "merging" || stage === "delivering") return "review";
  // 開始の操作をせずに進めたタスクは waiting のままなので、進み具合があれば動いているとみなす
  return stage === "working" || t.progress || t.reopened ? "running" : "waiting";
}

/** 最後の出来事からこれだけ過ぎても返答中のままなら、止まっているかもしれない */
const STALL_MS = 30 * 60_000;

export type WorkerRow = { call: Call; name: string; word: string; lamp: Lamp };
export type TaskRow = {
  task: Task;
  title: string;
  kind: Kind;
  stalled: boolean;
  /** 右に出す様子。who は text の前に付けるユーザーの名前 */
  why: { who?: string; text: string; warn: boolean };
  /** 今の手順の番号と全体の数「7/12」（無ければ ""） */
  steps: string;
  /** 行を押すと開く会話。結び付く会話が 1 つのときだけ（終わっていても開く）。無いときと 2 つ以上のときは null で、行は押せない */
  open: string | null;
  /** 結び付く会話が 1 つだけで、動いているか失敗していれば、行にまとめて出す */
  only: WorkerRow | null;
  /** 2 つ以上あれば、終わったものも含めて行の下に並べる */
  workers: readonly WorkerRow[];
  /** 行に出す AI（動いている会話が無ければ、最後に担当した会話の AI。無ければ null） */
  face: string | null;
  tip: readonly { label: string; text: string }[];
};

/** user は画面に出すユーザーの名前 */
type Input = { calls: readonly Call[]; tasks: readonly Task[]; busy: Readonly<Record<string, number>>; now: number; user: string };

const msOf = (at: string | null): number => Date.parse(at ?? "") || 0;

/** ワーカーの名前は API に無いので、タスクの番号と役割から作る。同じ名前が並ぶときだけ会話の番号を足す */
function workerRow(c: Call, all: readonly Call[], { busy }: Input): WorkerRow {
  const { word, lamp } = callState(c, busy[c.id]);
  const twin = all.some((x) => x.id !== c.id && x.role === c.role && x.task_id === c.task_id);
  const name = `${c.task_id ?? c.id}${c.role === "reviewer" ? "-review" : ""}${twin ? `-${c.id}` : ""}`;
  return { call: c, name, lamp, word: lamp === "run" ? "実行中" : lamp === "bad" ? (c.bad === "unknown" ? "結果不明" : "失敗") : word };
}

function whyOf(t: Task, kind: Kind, moving: boolean, since: number, { tasks, now, user }: Input): TaskRow["why"] {
  if (kind === "user") return { who: user, text: "待ち", warn: false };
  const state = taskState(t);
  if (state.warn) return { text: state.word, warn: true };
  const asks = questionTarget(t);
  if (asks) return { text: asks === "supervisor" ? "統括の判断待ち" : "判断待ち", warn: false };
  if (kind === "waiting") {
    const waits = waitsFor(t, tasks);
    const gone = waits.filter((n) => tasks.some((x) => x.id === n && isCancelled(x)));
    if (gone.length) return { text: `${gone.join("・")}取りやめ`, warn: true };
    if (waits.length) return { text: `${waits.join("・")}待ち`, warn: false };
    return { text: t.wanted ? "空き待ち" : "待ち", warn: false };
  }
  const step = t.progress ? stepWord(t.progress.description) : "";
  if (moving) return { text: step, warn: false };
  const wait = waitWord(since || null, now);
  return { text: [t.reopened ? "差し戻し中" : step ? `統括: ${step}` : "統括の番", wait].filter(Boolean).join(" "), warn: false };
}

function tipOf(t: Task, why: string, stalled: boolean, rows: readonly WorkerRow[]): TaskRow["tip"] {
  const { places, branch } = t.work;
  const p = t.progress;
  const state = taskState(t);
  return [
    { label: "様子", text: why },
    { label: "状態", text: [stageWord(t), t.reopened ? "差し戻し中" : t.report ? state.word : "", stalled ? "止まっているかも" : ""].filter(Boolean).join("・") },
    { label: "ワーカー", text: rows.map((w) => `${w.name}（${providerName(w.call.provider)}・${w.word}）`).join("・") },
    { label: "メモ", text: questionOf(t) },
    { label: "場所", text: [...places.map((x) => x.project), branch].filter(Boolean).join("・") },
    { label: "手順", text: p ? `${p.current}/${p.total} ${p.description}` : "" },
  ].filter((x) => x.text);
}

const num = (t: Task): number => Number(t.id.slice(1));
const byTurn = (a: TaskRow, b: TaskRow): number => RANK[a.kind] - RANK[b.kind] || num(a.task) - num(b.task);

const isFailed = (c: Call): boolean => !c.running && c.ending === "failed";
/** 行に結び付く会話: 動いているものと、進めている間は、同じ役割の代わりが始まっていない終わったもの */
const onRow = (kind: Kind, mine: readonly Call[]): Call[] => mine.filter((c, i) => c.running || ((kind === "running" || kind === "review") && !mine.slice(i + 1).some((x) => x.role === c.role)));

/** 未完了のタスクの行: ユーザー待ち・実行中・確認中・待ちの順で、番号の小さい順。どの会話が押せるかは、エージェントのタブ（attachWorkers）と同じ決まり */
export function taskRows(x: Input): TaskRow[] {
  return x.tasks
    .filter((t) => !t.completed)
    .map((task): TaskRow => {
      const kind = kindOf(task);
      const mine = workersOf(task, x.calls);
      const linked = onRow(kind, mine);
      const rows = linked.map((c) => workerRow(c, linked, x));
      const one = linked.length === 1 ? linked[0] : null;
      const running = linked.filter((c) => c.running && c.waiting_message_ids.length);
      const last = Math.max(msOf(task.active_at), ...mine.flatMap((c) => [msOf(c.updated_at), msOf(c.active_at)]));
      // コマンドを実行中なら、静かでも止まっているとはみなさない
      const stalled = kind === "running" && running.length > 0 && !running.some((c) => x.busy[c.id]) && last > 0 && !!x.now && x.now - last >= STALL_MS;
      const why = whyOf(task, kind, running.length > 0, last, x);
      return {
        task,
        title: taskTitle(task),
        kind,
        stalled,
        why,
        steps: task.progress ? `${task.progress.current}/${task.progress.total}` : "",
        open: one?.id ?? null,
        only: one && (one.running || isFailed(one)) ? rows[0] : null,
        workers: rows.length > 1 ? rows : [],
        face: kind === "waiting" && !linked.length ? null : ((linked[0] ?? mine.findLast((c) => c.role === "worker") ?? mine.at(-1))?.provider ?? null),
        tip: tipOf(task, (why.who ?? "") + why.text, stalled, rows),
      };
    })
    .sort(byTurn);
}

/** 全部のホストのタスクの行を、1 つのホストのときと同じ順に混ぜる。同じ順位ならホストの順 */
export function mixTasks<H>(lists: readonly { host: H; rows: readonly TaskRow[] }[]): { host: H; row: TaskRow }[] {
  return lists.flatMap(({ host, rows }) => rows.map((row) => ({ host, row }))).sort((a, b) => byTurn(a.row, b.row));
}

/** タスクの行に出ない、動いているワーカー（タスクが終わった後も残っているもの）と、タスクの記録が無い失敗したもの */
export function looseRows(x: Input): WorkerRow[] {
  const list = x.calls.filter((c) => isWorker(c) && (c.running ? !x.tasks.some((t) => t.id === c.task_id && !t.completed) : isFailed(c) && !c.task));
  return list.map((c) => workerRow(c, list, x));
}

/** 全部のホストの会話を、発言の新しい順に混ぜる。行はホストと会話の組で、番号だけにしない。発言の無い会話は、動いていれば（作ったばかり）先頭、終わっていれば最後 */
export function mixCalls<H extends { sys: { state: { calls: readonly Call[] } } }>(hosts: readonly H[], keep: (c: Call) => boolean): { host: H; call: Call }[] {
  return hosts
    .flatMap((host) =>
      host.sys.state.calls
        .filter(keep)
        .reverse()
        .map((call) => ({ host, call, at: Date.parse(call.updated_at ?? "") || (call.running ? Infinity : 0) })),
    )
    .sort((a, b) => (a.at === b.at ? 0 : b.at - a.at));
}

/** 一覧に出す名無しの数。対局などで一度に何十も並ぶので、残りは出さずにチャットを埋もれさせない */
const ANON_MAX = 3;
/** 一覧から外れた会話。終わったものは、送っていなくても外す */
export const isPast = (c: Call): boolean => !c.running || c.archived;
type TalkRow<H> = { host: H; call: Call };
/**
 * 一覧に出すチャットと名無し。どちらも新しい順で、全部のチャットの下に名無しを置く。
 * moved は、この一覧で外したか戻した行（その場に残す）、opened は左に開いている行。どちらの名無しも、数えずにいつも出す
 */
export function talkRows<H extends { sys: { state: { calls: readonly Call[] } } }>(hosts: readonly H[], moved: (x: TalkRow<H>) => boolean, opened: (x: TalkRow<H>) => boolean): TalkRow<H>[] {
  const live = mixCalls(hosts, isTalk).filter((x) => !isPast(x.call) || moved(x));
  const anon = live.filter((x) => isAnon(x.call));
  const over = new Set(anon.filter((x) => !moved(x) && !opened(x)).slice(ANON_MAX));
  return [...live.filter((x) => !isAnon(x.call)), ...anon.filter((x) => !over.has(x))];
}

/** 統括とパートナーの行の右端: モデル・エフォート・文脈の使用率。届いていない項目は出さない */
export function headInfo(x: Settings | null | undefined): { model: string; effort: string; ctx: Ctx | null } {
  return x ? { model: nowModelName(x), effort: x.selection.effort, ctx: nowContext(x) } : { model: "", effort: "", ctx: null };
}
