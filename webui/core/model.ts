/** 鷺沢システムの判定（DOM と通信に触らない） */
import type { Call, Capability, Catalog, Choice, FileInfo, Job, JobDetail, JobState, Message, Output, Partner, PcAsk, Permission, PermissionRequest, Progress, Provider, Selection, Settings, Status, Step, Supervisor, SystemError, Task } from "./api.ts";
import { contextPct, hhmm, type ContextUse } from "./format.ts";
import type { Place } from "./place.ts";
import { fromBase64 } from "./files.ts";

/** この画面で送った発言。uploading は新しいチャットの最初の発言で、添付の転送が終わるのを待っている（まだ送っていない）、sending は送信中、sent は受け付けられて履歴を待っている、unknown は届いたか分からない。files は添付の id（無ければ付けない）。steer があれば、その番号の発言への返答中の追加指示で、base は送る前の経過の最後の番号 */
export type Sending = { text: string; state: "uploading" | "sending" | "sent" | "unknown"; base: number; files?: readonly string[]; steer?: number };
type Texts = { drafts: Readonly<Record<string, string>>; sending: Readonly<Record<string, Sending>> };

export function without<T>(r: Readonly<Record<string, T>>, key: string): Record<string, T> {
  const next = { ...r };
  delete next[key];
  return next;
}

/** 文を下書きの前に足す（書いてあった文は後ろに残す）。過去の発言の再利用に使い、送信の状態には触らない */
export const addDraft = <S extends Texts>(s: S, id: string, text: string): S => ({ ...s, drafts: { ...s.drafts, [id]: [text, s.drafts[id]].filter(Boolean).join("\n") } });

/** この画面で送った発言を取り下げて、文を下書きに戻す（断られたとき・未確認をユーザーが戻すとき） */
export function takeBack<S extends Texts>(s: S, id: string): S {
  const sent = s.sending[id];
  return sent ? { ...addDraft(s, id, sent.text), sending: without(s.sending, id) } : s;
}

/** 添付の転送を待っている文を、下書きに戻す。まだ送っていないので「届いたか不明」にしない */
const unsent = <S extends Texts>(s: S): S => Object.keys(s.sending).filter((id) => s.sending[id].state === "uploading").reduce(takeBack, s);

/**
 * 表の統括が替わったので開き直す、新しい表の番号（移さないなら null）。移すのは、前の表を「表として」開いている間（onLead）だけ。
 * 送っている途中の文は、断られたら前の表の下書きに戻るので、結果が分かるまで待ってから書きかけごと移す
 */
export function nextLead({ status, calls, lead, onLead, sending }: Pick<Shown, "status" | "calls"> & Pick<Texts, "sending"> & { lead: string | null; onLead: boolean }): string | null {
  const front = status?.supervisor.front_id;
  if (!onLead || !lead || !front || front === lead || sending[lead]?.state === "sending") return null;
  return calls.some((c) => c.id === front) ? front : null;
}
/** 前の表に書きかけた文を、新しい表の下書きへ移す（送らない）。送った文は届いたかを前の会話の履歴で見るので、移さない */
export function carryDraft<S extends Texts>(s: S, from: string | null, to: string): S {
  const text = from && from !== to ? s.drafts[from] : "";
  return from && text ? addDraft({ ...s, drafts: without(s.drafts, from) }, to, text) : s;
}

/** 前の一覧に、読んだ分を重ねる。同じ番号のものは入れ替え、番号の順に並べる */
export function merged<T>(old: readonly T[], more: readonly T[], id: (x: T) => string): readonly T[] {
  if (!more.length) return old;
  const order = (x: T) => Number(/\d+$/.exec(id(x))?.[0]);
  return [...new Map([...old, ...more].map((x) => [id(x), x])).values()].sort((a, b) => order(a) - order(b));
}
export const mergeCalls = (old: readonly Call[], more: readonly Call[]): readonly Call[] => merged(old, more, (c) => c.id);
export const mergeTasks = (old: readonly Task[], more: readonly Task[]): readonly Task[] => merged(old, more, (t) => t.id);

/** 実行中のコマンドと、まだ知らせていない結果不明のコマンド（番号ごと）。終わったものは入らず、要れば詳細（Details）を読む */
export type Jobs = Readonly<Record<number, Job>>;
/** 変わっていなければ前と同じ参照にして、コマンドの行を描き直さない */
export function jobsAfter(old: Jobs, list: readonly Job[]): Jobs {
  const next = Object.fromEntries(list.map((x) => [x.id, x]));
  return JSON.stringify(next) === JSON.stringify(old) ? old : next;
}
/** コマンドの今の様子（詳細を読むまで分からなければ undefined） */
export const stateOf = (n: number, jobs: Jobs, details: Details): JobState | undefined => jobs[n]?.state ?? details[n]?.state;
const JOB_WORDS: Readonly<Record<JobState, string>> = { starting: "起動中", running: "実行中", finished: "終了", failed: "起動に失敗", unknown: "結果不明" };
/** コマンドの様子（一覧と経過のツールの行で同じ言葉）。起動の失敗・0 以外での終了・結果不明を分ける */
export const jobWord = (state: JobState, returncode: number | null = null): string => JOB_WORDS[state] + (state === "finished" && returncode !== null ? `（コード ${returncode}）` : "");
/** 再起動の予約で止めたコマンドの様子。失敗でも普通の終了でもない */
export const CUT = "再起動で止めた";
export const wasCut = (job: JobDetail | undefined): boolean => job?.stopped_by === "restart";
export const jobEnded = (state: JobState): boolean => state !== "starting" && state !== "running";
/** 読んだ詳細（番号ごと） */
export type Details = Readonly<Record<number, JobDetail>>;
/** 詳細を読む番号。まだ読んでいないものと、読んだときは実行中で、もう終わったもの */
export const staleJobs = (wanted: readonly number[], jobs: Jobs, details: Details): number[] => wanted.filter((n) => !details[n] || (!jobEnded(details[n].state) && jobs[n]?.state !== "running"));

/** 出力の続きを文字にする。文字の途中で切れた分は decoder が次まで持つ */
export const decodeOutput = (decoder: TextDecoder, out: Pick<Output, "data">): string => decoder.decode(fromBase64(out.data), { stream: true });

/** 操作ができるか。再起動待ちの間はできない */
export const canOperate = (x: { status: Status | null; error: SystemError | null }): boolean => !!x.status && !x.error && !x.status.restarting;

/** 会話ごとの設定と使用量（読んだものだけ） */
export type Heads = Readonly<Record<string, Settings>>;

/** 「システムの異常・未処理」から開いた発言 */
export type Spot = { conversation: string; message: number };
type Shown = { error: SystemError | null; hidden: boolean; status: Status | null; calls: readonly Call[]; tasks: readonly Task[]; past: boolean; messages: readonly Message[] | null; progress: Progresses; files: readonly FileInfo[] | null; jobs: Jobs; details: Details; capabilities: readonly Capability[] | null; heads: Heads; catalog: readonly Catalog[] | null; spot: Spot | null; tries: Tries };
/**
 * 失敗を状態に入れる。403（見る役）なら、読んだものを全部外して隠す。隠した状態は別の失敗では変わらず、読み直せたときだけ session.ts の read が戻す。
 * 書きかけと送信の状態には触らない
 */
export const withError = <S extends Shown>(s: S, error: SystemError): S => (error.status === 403 ? { ...s, error, hidden: true, status: null, calls: [], tasks: [], past: false, messages: null, progress: {}, files: null, jobs: {}, details: {}, capabilities: null, heads: {}, catalog: null, spot: null, tries: {} } : { ...s, error });

/** 読み直した履歴を前の履歴に重ねる。変わらない発言は前と同じ参照にして、描き直さない（返答の付いた発言で変わるのは、後から増える経過と、返送の状態だけ） */
export function mergeMessages(old: readonly Message[], now: readonly Message[]): readonly Message[] {
  return now.map((m, i) => (old[i]?.id === m.id && old[i].status === m.status && old[i].step_count === m.step_count && old[i].extra === m.extra && old[i].started_at === m.started_at && old[i].resets_at === m.resets_at && old[i].reply?.state === m.reply?.state && old[i].response_metadata?.needs_user === m.response_metadata?.needs_user ? old[i] : m));
}

/**
 * この会話に送れない・設定を変えられない理由（できるなら ""）。
 * ランタイムの中で起動した会話は HTTP から操作できない（writable が偽）
 */
export function readOnlyReason(call: Call): string {
  if (!call.running) return "この会話は終了した。";
  return call.writable ? "" : "この会話には送信も設定の変更もできない。";
}

/** 返答待ちの先頭の発言が、休止からの復帰を待っているか。受け付けてから復帰が始まるまでの間も含める */
export const isRousing = (c: Pick<Call, "activity">, m: Pick<Message, "started_at">): boolean => !m.started_at && (c.activity === "asleep" || c.activity === "waking");

/** この AI を画面から起動・再開できるか（能力をまだ読めていなければ偽） */
export const startable = (provider: string, able: readonly Capability[] | null): boolean => !!able?.some((x) => x.provider === provider && x.http);

/** 新しいチャットの画面に並べる AI */
export const STARTABLE: readonly Provider[] = ["claude", "codex", "agy"];
/** 新しいチャットの画面で最初に選ばれている AI */
export const FIRST_PICK: Provider = "codex";
/** 選んでいる AI が入っていないか未ログインなら、使える方（Codex・Claude の順）。どちらも使えないか、まだ分からなければそのまま */
export const usablePick = (provider: Provider, able: readonly Capability[] | null): Provider =>
  ([provider, FIRST_PICK, "claude"] as const).find((p) => able?.some((x) => x.provider === p && x.http && x.logged_in)) ?? provider;
/**
 * この AI を新しく起動できない理由（できるなら ""、まだ分からなければ null）。
 * まだ能力を読めていない間は、最初に選ばれている AI だけを起動できる
 */
export function startBlock(provider: Provider, able: readonly Capability[] | null): string | null {
  if (!able) return provider === FIRST_PICK ? "" : null;
  return startable(provider, able) ? "" : "今のランタイムでは起動できない";
}

/** 終了した会話をこの画面で再開できない理由（できるなら ""）。再開はチャット・統括・名無しだけ。"" でも、AI の側の記録が消えていれば失敗する */
export function resumeBlock(call: Call, able: readonly Capability[] | null): string {
  if (isWorker(call)) return "ワーカーとレビュワーは再開できない。続きは担当の統括に頼む。";
  if (!call.resumable) return `記録が足りず再開できない。${call.role === "supervisor" || isPartner(call) ? "" : "続けるには、新しいチャットで経緯を伝える。"}`;
  if (!able) return "再開できるかを確認できていない。";
  return startable(call.provider, able) ? "" : `${providerName(call.provider)} の会話は再開できない。`;
}

/**
 * 止まった表の統括（一度もいなければ null）を再開できないときの、サーバー側での対処。統括の新しい起動はこの画面から頼めない。
 * ランタイムが起動し直すときに統括を起動するのは、表がいないときと、一度も使っていない表につなぎ直すときだけ。明示的に止めた表には何もせず、発言があるのに再開の記録が無い表は復帰に失敗する
 */
export const serverHelp = (call: Pick<Call, "message_count" | "resumable" | "ending"> | null): string =>
  !call || (!call.message_count && !call.resumable && call.ending !== "stopped") ? "この画面からは起動できない。対象のホストでランタイムを再起動すると、統括の起動を試みる。" : "この画面からは新しい統括を起動できない。対象のホストで起動する。";

/** 今の表に替わられた、再開させない過去の統括か。表が動いているか交代の途中なら、再開した統括は表にならない */
export const isReplaced = (call: Pick<Call, "role" | NamedBy>, x: Supervisor): boolean =>
  call.role === "supervisor" && !!x.front_id && x.front_id !== call.id && (x.front_running || !!x.handover);

/** 統括を再開したときの表の扱い（統括でなければ ""）。isReplaced が偽の間だけ使う。再開した統括が表と未完了のタスクを引き受ける */
export function resumeRole(call: Call, x: Supervisor): string {
  if (call.role !== "supervisor") return "";
  if (x.front_id === call.id) return "表の統括のまま続ける。";
  return `表の統括になり、${x.front_id ? `終了した ${x.front_id} から` : ""}未完了のタスクを引き受ける。`;
}

/** 今のモデルの名前（分からなければ ""） */
export const nowModelName = ({ selection: c }: Settings): string => c.models.find((m) => m.id === c.model)?.name ?? c.model;
/** 文脈の使用量。上限が分からなければ割合（pct）は null で、使った量だけを出す。量も分からなければ null */
export type Ctx = Omit<ContextUse, "pct"> & { pct: number | null; word: string };
export function nowContext(x: Settings | null | undefined): Ctx | null {
  const { context_used: used = null, context_max: max = null } = x?.effective ?? {};
  if (used === null) return null;
  const n = used.toLocaleString("ja-JP");
  const known = max === null ? null : contextPct({ used, max });
  return known ? { ...known, word: `${known.pct}%` } : { pct: null, tone: "ok", title: `文脈 ${n} トークン（上限は不明）`, word: used < 1000 ? n : `${Math.round(used / 1000)}k` };
}

/** 何も変えない指定（変更では今のまま、再開では前回のまま） */
export const KEEP: Choice = { model: "", effort: "" };
/** 選択中の値。選んでいないか候補から消えたモデルは開いたときの値に、エフォートが選んだモデルに無ければ、そのモデルで選ぶ値にする */
export function pickOf(c: Selection, chosen: Partial<Choice>): Choice {
  const m = c.models.find((x) => x.id === chosen.model) ?? c.models.find((x) => x.id === c.model);
  const effort = chosen.effort ?? c.effort;
  if (!m) return { model: c.model, effort };
  // 今のモデルでは、分からない値も候補に無い値もそのままにする。開いただけで変えない
  return { model: m.id, effort: m.efforts.includes(effort) ? effort : m.id === c.model ? c.effort : m.default };
}
/** 会話の設定から変えて送る値。モデルを替えるなら、同じエフォートでも見えている値を送る */
export function diffOf(c: Selection, pick: Choice): Choice {
  const moved = pick.model !== c.model;
  return { model: moved ? pick.model : "", effort: moved || pick.effort !== c.effort ? pick.effort : "" };
}
const DAY_MS = 24 * 60 * 60_000;
/** モデルの取得を頼むか: 控えが無いか 1 日以上前のとき。取得中と、失敗した後（押して取り直すまで）は頼まない */
export const staleCatalog = (x: Catalog, now: number): boolean => !x.checking && !x.failed && (!x.models || !(now - Date.parse(x.fetched_at ?? "") < DAY_MS));

/** 稼働中の会話の設定の変更。accepted は受付だけで、まだ変わっていない（受付済みの発言が終わってから変わる）。unknown は届いたか分からない。base は送る前に読んだ最後の番号 */
export type Change = Choice & { state: "sending" | "accepted" | "unknown" | "done" | "failed"; base: number };
export type Changes = Readonly<Record<string, Change>>;
export const changing = (x: Change | undefined): boolean => x?.state === "sending" || x?.state === "accepted";
/** 変更の結果を会話から見る。base までのものは、前の変更の結果 */
export function settleChanges(changes: Changes, calls: readonly Call[]): Changes {
  const done = calls.flatMap(({ id, settled: x }) => (x && changes[id] && x.event_id > changes[id].base && changes[id].state !== "done" && changes[id].state !== "failed" ? [[id, { ...changes[id], state: x.ok ? "done" : "failed" }] as const] : []));
  return done.length ? { ...changes, ...Object.fromEntries(done) } : changes;
}

/** 時刻の「12/7 19:00」の形（日本時間。無い・読めない値は ""） */
export const resetAt = (at: string | null | undefined): string => (at && !Number.isNaN(Date.parse(at)) ? hhmm(at) : "");

/** 利用枠の名前。知らない名前はそのまま出す */
export function limitName(name: string): string {
  const known = ({ five_hour: "5 時間", "5h": "5 時間", seven_day: "週", "7d": "週" } as Readonly<Record<string, string>>)[name];
  if (known) return known;
  // Antigravity の枠は、組の名前の後に期間が付く
  const group = /^(.+) (weekly|5h)$/.exec(name);
  if (group) return `${group[1]} ${group[2] === "5h" ? "5 時間" : "週"}`;
  const minutes = Number(/^(\d+)m$/.exec(name)?.[1] ?? 0);
  if (!minutes) return name;
  return minutes === 10080 ? "週" : minutes % 1440 === 0 ? `${minutes / 1440} 日` : minutes % 60 === 0 ? `${minutes / 60} 時間` : `${minutes} 分`;
}

/** 送った発言（base は送る前の最後の番号）が、履歴に出ているか。添付があれば、その発言に全部付いているかも見る */
export const arrived = (messages: readonly Message[], sent: Omit<Sending, "state">, files: readonly FileInfo[] | null): boolean =>
  messages.some((m) => m.id > sent.base && m.source === "user" && m.text === sent.text && (sent.files ?? []).every((id) => files?.some((f) => f.id === id && f.message_ids.includes(m.id))));

/** 送った追加指示（base は送る前の経過の最後の番号）が、その発言の経過に出ているか。伝わったかは、その経過の state で見る */
export const steered = (progress: Progresses, sent: Omit<Sending, "state">): boolean =>
  sent.steer !== undefined && !!progress[sent.steer]?.steps.some((x) => x.kind === "steer" && x.id > sent.base && x.text === sent.text);

/**
 * 返答の宛先（「→ T5」「→ desktop-pc 統括」）。ユーザーの発言とランタイムの通知への返答は ""。統括からの依頼への返答も、終わっても統括には戻らないので "" にする（統括にも戻るパートナーの会話だけは出す。partner）。
 * 送り元に届いたと分かるまでは、届いたように見せない（別の機械に届いたかは、履歴では分からない）。
 */
export function replyTo(m: Pick<Message, "metadata" | "sender_id" | "status" | "reply">, calls: readonly Pick<Call, NamedBy | "role">[], partner = false): string {
  if (m.metadata?.kind === "peer_request") return `→ ${m.metadata.host} 統括`;
  const c = calls.find((x) => x.id === m.sender_id);
  if (!m.sender_id || (c?.role === "supervisor" && !partner) || m.reply?.state === "unneeded") return "";
  const state = m.status !== "completed" || m.reply?.state === "returned" ? "" : m.reply?.state === "waiting" ? " 返送中" : " 届いていない";
  return `→ ${c ? labelOf(c) : m.sender_id}${state}`;
}

/** 返答や起動後の続きが得られなかった理由。未知の値には LOST を使う */
const LOST = "返答を受け取れなかった";
const FAILS: Readonly<Record<string, string>> = { interrupted: "返答を中断した", wake: "会話の復帰に失敗" };
const failOf = (why: string): string => FAILS[why] ?? LOST;

const FEATURES: Readonly<Record<string, string>> = { chrome: "Chrome", computer_use: "アプリ操作" };
export const featureName = (x: Pick<Permission, "feature">): string => FEATURES[x.feature] ?? x.feature;
const NEEDS: Readonly<Record<string, string>> = { read: "読み取り", operate: "操作", act: "重要操作", upload: "ファイルのアップロード", stream: "タブの配信開始", tabs: "全タブ一覧の読み取り", history: "閲覧履歴の読み取り", apps: "全アプリ一覧の読み取り", installed_apps: "インストール済みアプリ一覧の読み取り", attach: "未割当の取得" };
/** 必要な許可（「重要操作（送信ボタンを押す）」など） */
export const needsWord = ({ needs, action }: Pick<Permission, "needs" | "action">): string => (NEEDS[needs] ?? needs) + (action ? `（${action}）` : "");
/** 操作先のホストと、サイトかアプリ */
export const permissionPlace = ({ host, target_name: name }: Pick<Permission, "host" | "target_name">): string => `${host} ／ ${name}`;

/** 通知の行に出す題を metadata だけから作る。kind がないか未知の値なら "" を返し、行には「通知」とだけ出す */
export function noticeTitle({ metadata: d }: Pick<Message, "metadata">, calls: readonly Pick<Call, NamedBy | "role">[]): string {
  const who = (id: string) => {
    const c = calls.find((x) => x.id === id);
    return c ? callName(c) : id;
  };
  switch (d?.kind) {
    case "reply":
      return `${who(d.conversation_id)} の返答${d.failure ? `: ${failOf(d.failure)}` : ""}`;
    case "report":
      return `${d.task_id} ワーカー最終報告`;
    case "result":
      return `${d.task_id} ${d.cancelled ? "取りやめ" : "完了"}`;
    case "job":
      return `${d.label ? `${d.label}・` : ""}ジョブ #${d.job_id} ${jobWord("finished", d.returncode)}`;
    case "long_job":
      return ["長く動いているコマンド", d.conversation_id && who(d.conversation_id), d.job_id && `ジョブ #${d.job_id}`, d.minutes && `開始から ${d.minutes} 分`].filter(Boolean).join("・");
    case "available":
      return `${d.task_id} を${d.action === "start" ? "開始" : "再開"}できます`;
    case "boot":
      return "起動";
    case "permission":
      if (d.needs === "stream") return `${d.result === "allowed" ? "配信開始" : "配信を拒否"}｜${featureName(d)}｜${permissionPlace(d)}`;
      return `${d.result === "allowed" ? "許可" : "拒否"}｜${featureName(d)}・${needsWord(d)}｜${permissionPlace(d)}`;
    case "unrevived":
      return `${d.conversation_id ? `${who(d.conversation_id)} の` : ""}起動後の続き${d.reason ? `: ${failOf(d.reason)}` : ""}`;
    case "brief":
      return "未完了タスク";
    case "handover":
      return { prepare: "交代の準備", ask: `交代${d.successor_id ? ` → ${d.successor_id}` : ""}`, cancelled: "交代の中止" }[d.stage];
    case "peer_request":
      return `別のホスト ${d.host} の統括 ${d.conversation_id} からの依頼`;
    case "peer_reply":
      return `別のホスト ${d.host} の統括${d.conversation_id ? ` ${d.conversation_id} ` : ""}から${d.failed ? "返事を受け取れなかった" : "の返事"}`;
    default:
      return "";
  }
}
/** 失敗を知らせる通知か。該当する行は赤で出す */
export function noticeFailed({ metadata: d }: Pick<Message, "metadata">): boolean {
  if (d?.kind === "job") return d.returncode !== 0;
  return d?.kind === "unrevived" || (d?.kind === "reply" && !!d.failure) || (d?.kind === "peer_reply" && !!d.failed);
}
/** 題だけで中身が分かる通知か。見出しの行に本文の 1 行目を出さない */
export function noticePlain(m: Pick<Message, "metadata">): boolean {
  const kind = m.metadata?.kind;
  return noticeFailed(m) || (!!kind && ["job", "long_job", "available", "boot", "permission", "handover"].includes(kind));
}
/** 統括からの発言に、ユーザーの確認や操作を求める印が付いているか */
export const asksUser = ({ metadata: d }: Pick<Message, "metadata">): boolean => !!d && d.kind === undefined && !!d.needs_user;
/** 返答にユーザーの確認や操作を求める印が付いているか。生成中は、発言よりも頻繁に更新する経過（p）を見る */
export const replyAsksUser = (m: Pick<Message, "status" | "response_metadata">, p: Progress | undefined): boolean => !!(m.status === "pending" && p ? p : m).response_metadata?.needs_user;

/** 開いている会話の、発言ごとの経過 */
export type Progresses = Readonly<Record<number, Progress>>;

/** AI が今返答している発言の番号（いなければ null）。経過を読めているときだけ分かり、中断と追加指示はこの番号にだけ送る。順番待ちの発言は含めない */
export function replying(messages: readonly Message[] | null, progress: Progresses): number | null {
  const m = messages?.find((x) => x.status === "pending");
  return m?.started_at && progress[m.id]?.status === "pending" ? m.id : null;
}

/** 経過を読む発言。返答中のものは毎回、ほかは want（開いた・追加指示や遅れた返答がある）と前に読んだもののうち、まだ変わり得るものだけ */
export function toRead(messages: readonly Message[], progress: Progresses, want: ReadonlySet<number>): number[] {
  const first = messages.find((x) => x.status === "pending")?.id;
  return messages
    .filter((m) => {
      const p = progress[m.id];
      if (m.id === first && m.started_at) return true;
      if (!p) return want.has(m.id) && m.step_count > 0;
      // 中断した返答のコマンドは、返答を閉じた後に終わる（会話の changed_event_id は増えない）
      return p.status !== m.status || p.steps.length < m.step_count || p.steps.some((x) => x.state === "running");
    })
    .map((m) => m.id);
}

/** 読み直した経過を重ねる。変わらないものは前と同じ参照にして、描き直さない */
export function mergeProgress(old: Progresses, numbers: readonly number[], now: readonly Progress[]): Progresses {
  let next = old;
  const same = (a: Step | undefined, b: Step) => !!a && a.id === b.id && a.state === b.state && a.job_id === b.job_id && a.returncode === b.returncode && a.detail === b.detail;
  numbers.forEach((n, i) => {
    const a = old[n];
    const b = now[i];
    if (a && a.status === b.status && a.draft === b.draft && a.omitted_count === b.omitted_count && a.hidden_count === b.hidden_count && a.response_metadata?.needs_user === b.response_metadata?.needs_user && a.steps.length === b.steps.length && b.steps.every((x, j) => same(a.steps[j], x))) return;
    next = { ...next, [n]: { ...b, steps: b.steps.map((x, j) => (same(a?.steps[j], x) ? a!.steps[j] : x)) } };
  });
  return next;
}

/** 開いた会話に名前の出る、ほかの会話（送り元・通知の相手・担当の統括）。別のホストの番号は含めない */
export const peopleOf = (call: Call | undefined, messages: readonly Message[]): string[] =>
  [call?.task?.supervisor_id, ...messages.flatMap(({ sender_id: sender, metadata: d }) => [sender, d?.kind === "reply" || d?.kind === "long_job" || d?.kind === "unrevived" ? d.conversation_id : null])].filter((id) => !!id) as string[];

/** 「次の発言として送る」を選んだときの、返答中だった発言（会話ごと）。その返答が終われば効かない */
export type Later = Readonly<Record<string, number>>;
/** 書いた文の送り方。steer は今の返答へ伝える、next は次の発言、wait は返答の状態がまだ分からず送れない */
export type Way = { to: "steer"; message: number } | { to: "next" } | { to: "wait" };
/**
 * 返答中の発言は、今の返答へ伝える。中継か AI が対応していない・添付がある・次の発言を選んだ（later）ときは、次の発言として送る。
 * able は追加指示に対応しているか（能力をまだ読めていなければ null）
 */
export function sendWay(messages: readonly Message[] | null, progress: Progresses, able: boolean | null, attached: boolean, later: number | undefined): Way {
  if (!messages) return { to: "wait" };
  const m = messages.find((x) => x.status === "pending");
  if (!m?.started_at || able === false || attached || later === m.id) return { to: "next" };
  const now = able ? replying(messages, progress) : null;
  return now === null ? { to: "wait" } : { to: "steer", message: now };
}

const REASONS: Readonly<Record<string, string>> = {
  interrupted: "返答を中断した",
  limit: "利用枠の上限",
  auth: "ログイン切れ",
  busy: "混み合っている",
  rejected: "発言を断られた",
  closed: "接続が終わった",
};
/** 返答を得られなかった理由。上限なら復旧時刻も出す（過ぎていても、使えるとは限らない） */
export function failWord(m: Pick<Message, "reason" | "resets_at">): string {
  if (m.reason === "interrupted") return REASONS.interrupted!;
  // 返答の失敗と違い、AI は何も受け取っていないので、そのまま送り直せる
  if (m.reason === "wake") return "復帰に失敗し、AI に届かなかった";
  const why = REASONS[m.reason ?? ""];
  const word = `返答に失敗${why ? `: ${why}` : ""}`;
  if (m.reason !== "limit") return word;
  const at = resetAt(m.resets_at);
  return `${word}（${at ? `復旧予定 ${at}` : "復旧時刻は不明"}）`;
}

/** 記録から分けて残した長い文字列。path は記録の中の場所で、そこには頭（data URL の種類など。無ければ ""）だけが残る */
export type Cut = { path: (string | number)[]; blob: string; size: number };
/** 記録の 1 行。raw は受け取ったままの文、data は届いた JSON（読み取れない行では undefined）、lost はこの行の前に保存できなかった件数 */
export type DetailRow = { raw: string; at: string; from: string; kind: string; data?: unknown; cut: Cut[]; lost: number };

/** 読んだ分を行に分ける。途中で切れた行も、読めた文のまま残す */
export function detailRows(text: string): DetailRow[] {
  return text.split("\n").filter(Boolean).map((raw) => {
    try {
      const { at = "", from = "", kind = "", data = null, cut = [], lost = 0 } = JSON.parse(raw) as Partial<DetailRow>;
      return { raw, at, from, kind, data, cut, lost };
    } catch {
      return { raw, at: "", from: "", kind: "", cut: [], lost: 0 };
    }
  });
}

const KINDS: Readonly<Record<string, string>> = { call: "呼び出し", update: "途中の知らせ", result: "結果", stopped: "再起動で止めた（結果は AI に返していない）" };
/** 記録の 1 行の見出し。どちらの側から届いたかで、実行した値と AI に見せた値を見分ける */
export function detailHead(x: DetailRow): string {
  if (x.data === undefined) return "途中で切れた記録";
  return [timeText(x.at), x.from === "mcp" ? "シェル MCP" : `${providerName(x.from)} の CLI`, KINDS[x.kind] ?? x.kind].filter(Boolean).join("・");
}

export const timeText = (at: string | null): string => (at && !Number.isNaN(Date.parse(at)) ? new Date(at).toLocaleTimeString("ja-JP", { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "");
export const bytesText = (n: number): string => (n < 1024 ? `${n} B` : n < 1024 * 1024 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1024 / 1024).toFixed(1)} MB`);

/** 文字列に入った JSON。ツールの結果は、JSON を文字列にして包んでいることが多い */
function inner(text: string): object | null {
  if (!/^\s*[[{]/.test(text)) return null;
  try {
    return JSON.parse(text) as object;
  } catch {
    return null;
  }
}

/** 届いた JSON を、形を問わず字下げで並べた文。文字列の改行はそのまま見せる。正確な形は生データで見る */
export function readable(data: unknown, cuts: readonly Cut[] = []): string {
  const long = new Map(cuts.map((c) => [JSON.stringify(c.path), c.size]));
  const lines: string[] = [];
  const add = (pad: string, name: string, value: unknown, path: (string | number)[], known: boolean) => {
    const put = (x: string) => lines.push(pad + (name ? `${name}: ` : "") + x);
    const nest = (items: [string | number, unknown][], note: string, within: boolean) => {
      if (name) lines.push(`${pad}${name}:${note}`);
      for (const [k, v] of items) add(name ? `${pad}  ` : pad, typeof k === "number" ? `- ${k + 1}` : k || '""', v, [...path, k], within);
    };
    const size = known ? long.get(JSON.stringify(path)) : undefined;
    if (size !== undefined) return void put(`${String(value)}（続きは下。${bytesText(size)}）`);
    // 深すぎる入れ子は、そのままの形で出す
    if (path.length > 40 || value === null || (typeof value !== "object" && typeof value !== "string")) return void put(JSON.stringify(value) ?? "");
    const found = typeof value === "string" ? inner(value) : value;
    if (found) {
      const items: [string | number, unknown][] = Array.isArray(found) ? found.map((v, i) => [i, v]) : Object.entries(found);
      if (items.length) return nest(items, typeof value === "string" ? "（JSON の文字列）" : "", known && typeof value !== "string");
      return void put(Array.isArray(found) ? "[]" : "{}");
    }
    const text = value as string;
    // 数や真偽値と見分けられない文字列には、引用符を付ける
    if (!text.includes("\n")) return void put(text.trim() !== text || /^(|true|false|null|-?\d[\d.eE+-]*)$/.test(text) ? JSON.stringify(text) : text);
    if (name) lines.push(`${pad}${name}:`);
    for (const line of text.replace(/\n$/, "").split("\n")) lines.push(`${pad}${name ? "  | " : ""}${line}`);
  };
  add("", "", data, [], true);
  return lines.join("\n");
}

/** 発言に付ける、ユーザーの添付か AI が渡したファイル */
export const filesOf = (files: readonly FileInfo[] | null, source: FileInfo["source"], message: number): FileInfo[] => files?.filter((f) => f.source === source && f.message_ids.includes(message)) ?? [];
/** 発言の途中でないときに AI が渡したファイル */
export const looseFiles = (files: readonly FileInfo[] | null): FileInfo[] => files?.filter((f) => f.source === "ai" && !f.message_ids.length) ?? [];

const ROLES: Readonly<Record<string, string>> = { chat: "チャット", supervisor: "統括", partner: "パートナー", worker: "ワーカー", reviewer: "レビュワー", anonymous: "名無し" };
export const roleName = (role: string): string => ROLES[role] ?? role;
type NamedBy = "id" | "task_id" | "partner_id";
/** 会話の名前に使う番号。ワーカーとレビュワーは担当タスク、パートナーは個体の id、ほかは会話の id */
export const labelOf = (c: Pick<Call, NamedBy>): string => c.task_id ?? c.partner_id ?? c.id;
/** 会話の固有の番号。同じタスク・同じ役割の会話が並ぶので、タスクや個体の番号に添えて出す。labelOf と同じなら "" */
const ownId = (c: Pick<Call, NamedBy>): string => (c.id === labelOf(c) ? "" : c.id);
/** 会話の名前（送る相手など） */
export const callName = (c: Pick<Call, NamedBy | "role">): string => `${labelOf(c)} ${roleName(c.role)}${ownId(c) ? `（${ownId(c)}）` : ""}`;
const PROVIDERS: Readonly<Record<string, string>> = { claude: "Claude", codex: "Codex", agy: "Antigravity" };
export const providerName = (p: string): string => PROVIDERS[p] ?? p;

/** 開いているものが会話か（タスクは T1、新しい会話の画面は new） */
export const isCallId = (id: string | null): id is string => !!id && /^(C|A|AN|SV|P)\d+$/.test(id);

/** 名無し（AN1）。プログラムが作って話しかける会話で、失敗もそのプログラムが扱う */
export const isAnon = (c: Pick<Call, "role">): boolean => c.role === "anonymous";
/** チャットの欄に並べる会話か */
export const isTalk = (c: Pick<Call, "role">): boolean => c.role === "chat" || isAnon(c);

/** パートナー（P1）。設定にある個体ごとに 1 つの会話が続く */
export const isPartner = (c: Pick<Call, "role">): boolean => c.role === "partner";
/** 画面に短く出す会話の番号 */
export const shortName = (c: Pick<Call, NamedBy | "role">): string => c.task_id ?? c.id;
/** 会話のパートナー。設定から外れていれば undefined */
export const partnerOf = (c: Pick<Call, "role" | NamedBy>, status: Status | null): Partner | undefined => (isPartner(c) ? status?.partners.find((p) => p.id === c.partner_id) : undefined);
/** パートナーの様子。word は、いつもどおり使える間は "" */
export function partnerState(p: Partner, c: Call | undefined, status: Status | null): { word: string; lamp: Lamp } {
  if (p.starting) return { word: "準備中", lamp: "run" };
  if (c?.activity === "waking") return { word: "接続中", lamp: "run" };
  if (p.failure) return { word: "つながらない", lamp: "bad" };
  if (!c) return { word: "準備中", lamp: null };
  return { word: c.running ? "" : "停止中", lamp: talkLamp(c, status, callState(c).lamp) };
}

/** アーカイブと解除ができるチャット（名無しも）か。writable は終了した会話ではいつも偽で、内部の会話かは分からないので、稼働中だけ見る（終了した内部の会話はランタイムが断る） */
export const archivable = (c: Call): boolean => isTalk(c) && (!c.running || c.writable);

/** 一覧に無い会話なら null */
export function placeOf(id: string, calls: readonly Call[]): Place | null {
  const link = calls.find((c) => c.id === id)?.link;
  return link ? { id, link } : null;
}
export const samePlace = (a: Place | null, b: Place | null): boolean => a?.id === b?.id && a?.link === b?.link;
/** URL の場所が、今のランタイムにあるか。番号と link の両方が完全に一致した会話だけ（似た会話は探さない） */
export const placeFound = (at: Place, calls: readonly Call[]): boolean => calls.some((c) => c.id === at.id && c.link === at.link);

/** 会話ごとの識別子（link）。ランタイムが再起動しても、番号と link が両方とも同じなら同じ会話 */
export type Links = Readonly<Record<string, string>>;
export const linksOf = (calls: readonly Call[]): Links => Object.fromEntries(calls.map((c) => [c.id, c.link]));
/** 会話の表示を作り直すかを決める値。再起動の後も同じ会話なら同じ値 */
export const callKey = (call: Pick<Call, "id" | "link">): string => `${call.link}/${call.id}`;

/** 宛先が会話でない書きかけ: 新しい会話の画面と、統括がまだいないときの入力欄（統括が起動したら、その入力欄へ移る） */
export const NEW = "new";
export const FIRST = "first";

/** 宛先の無くなった文と添付の知らせを置く入力欄。to（表の統括。パートナーだけの画面では、その今の会話）か、いなければ FIRST */
export const strayTo = (calls: readonly Call[], to: string | null | undefined): string => (to && calls.some((c) => c.id === to) ? to : FIRST);

type Linked = Texts & { later: Later; lead: string | null; links: Links; picked: string | null; onLead: boolean };
/**
 * ランタイムが再起動した後の、書きかけと開いているもの。calls は再起動の後に読んだもの、to は宛先の無くなった文の移し先（strayTo）。
 * 番号と link が両方とも同じ会話のものは残し、受け付けられていた文は、履歴に出るまで「届いたか不明」にする（送り直さない）。
 * 添付の転送を待っていた文は、まだ送っていないので下書きに戻す。
 * 同じと確かめられない会話の文は、送った文も含めて、to の下書きに移す（送らない）。いなければ FIRST に置く。
 * 開いているものも、確かめられなければ外す（表の統括を開くのは session.ts）
 */
export function relink<S extends Linked>(old: S, calls: readonly Call[], to: string | null | undefined): S {
  const s = unsent(old);
  const links = linksOf(calls);
  const kept = (id: string | null): id is string => !!id && !!s.links[id] && s.links[id] === links[id];
  const free = (id: string) => id === NEW || id === FIRST;
  const pickIf = <T>(r: Readonly<Record<string, T>>, ok: (id: string) => boolean) => Object.fromEntries(Object.entries(r).filter(([id]) => ok(id)));
  const mine = (id: string) => kept(id) || free(id);
  const sending = Object.fromEntries(Object.entries(pickIf(s.sending, kept)).map(([id, x]) => [id, x.state === "sent" ? { ...x, state: "unknown" as const } : x]));
  const stray = [...new Set([...Object.keys(s.sending), ...Object.keys(s.drafts)])].filter((id) => !mine(id)).flatMap((id) => [s.sending[id]?.text ?? "", s.drafts[id] ?? ""]).filter((x) => x.trim());
  const next = { ...s, links, sending, drafts: pickIf(s.drafts, mine), later: pickIf(s.later, kept), lead: kept(s.lead) ? s.lead : null };
  const at = !isCallId(s.picked) || kept(s.picked) ? {} : { picked: null, onLead: false };
  return { ...(stray.length ? addDraft(next, strayTo(calls, to), stray.join("\n")) : next), ...at };
}

/** ブラウザのタブに残す書きかけと、開いているもの。宛先の番号は instance か links と組でだけ使う。at は URL に出る場所、lead は最後に表として開いた統括（読み込み直す間に交代しても、その書きかけを新しい表へ移す） */
export type Saved = Texts & { instance: string; later: Later; lead: string | null; links: Links; at: Place | null };
/** 残す値。link は書きかけの宛先と、最後の表と、開いているものの分だけ。添付の転送を待っている文は、読み込み直すと添付が残らないので下書きとして残す */
export function savedOf(s: Linked, instance: string): Saved {
  const { drafts, sending } = unsent<Texts>(s);
  const used = new Set([...Object.keys(drafts), ...Object.keys(sending), ...Object.keys(s.later), s.lead, s.picked]);
  const at = s.onLead || !isCallId(s.picked) || !s.links[s.picked] ? null : { id: s.picked, link: s.links[s.picked] };
  return { instance, drafts, sending, later: s.later, lead: s.lead, links: Object.fromEntries(Object.entries(s.links).filter(([id]) => used.has(id))), at };
}

/** 残した値を読む。送信の途中だった文は「未確認」にする（送り直さない）。ランタイムが替わっていれば、この後 relink で宛先を確かめる。形の違う値は捨て、読めなければ null */
export function readSaved(json: string | null): Saved | null {
  let v: Partial<Saved> | null;
  try {
    v = JSON.parse(json ?? "null") as Partial<Saved> | null;
  } catch {
    return null;
  }
  if (!v || typeof v !== "object") return null;
  const entries = (x: unknown) => Object.entries(x && typeof x === "object" ? x : {}) as [string, unknown][];
  const texts = (x: unknown) => Object.fromEntries(entries(x).filter((e): e is [string, string] => typeof e[1] === "string"));
  const sending: Record<string, Sending> = {};
  for (const [id, x] of entries(v.sending)) {
    const y = x as Partial<Sending> | null;
    if (typeof y?.text === "string" && typeof y.base === "number") {
      const files = Array.isArray(y.files) ? y.files.filter((f) => typeof f === "string") : [];
      sending[id] = { text: y.text, base: y.base, state: y.state === "sent" ? "sent" : "unknown", ...(files.length ? { files } : {}), ...(typeof y.steer === "number" ? { steer: y.steer } : {}) };
    }
  }
  const later = Object.fromEntries(entries(v.later).filter((e): e is [string, number] => typeof e[1] === "number"));
  const at = v.at && typeof v.at === "object" && typeof v.at.id === "string" && typeof v.at.link === "string" ? v.at : null;
  return { instance: typeof v.instance === "string" ? v.instance : "", drafts: texts(v.drafts), sending, later, lead: typeof v.lead === "string" ? v.lead : null, links: texts(v.links), at };
}

/** 会話の様子（一覧の右端の言葉とランプ） */
/** hold は、返答は終わっていて、裏のコマンドを待っているもの。jobs はその会話の実行中のコマンドの数 */
/** ask はユーザーの対応待ち（チャットの一覧と履歴の行だけ。talkLamp） */
export type Lamp = "run" | "hold" | "bad" | "ask" | null;
export function callState(c: Call, jobs = 0): { word: string; lamp: Lamp } {
  if (!c.running) return c.ending === "failed" ? { word: "失敗", lamp: "bad" } : { word: "終了", lamp: null };
  if (c.waiting_message_ids.length) return { word: "作業中", lamp: "run" };
  if (c.bad) return { word: c.bad === "unknown" ? "結果不明" : "返答なし", lamp: "bad" };
  return jobs ? { word: `待機中: 裏の作業 ${jobs}`, lamp: "hold" } : { word: "待機中", lamp: null };
}

/** ユーザーの返事を待っているチャットかパートナーか */
const awaitsReply = (c: Call): boolean => (isTalk(c) || isPartner(c)) && !!c.needs_user;
/** ユーザーの返事か、操作の許可を待っている会話か。ランタイムの値だけで決め、開いた・読んだでは変えない */
export const awaitsUser = (c: Call, status: Status | null): boolean => awaitsReply(c) || !!status?.requests.some((x) => x.conversation_id === c.id);
/** 一覧と履歴の行のランプ: 失敗、ユーザーの対応待ち、作業中の順に優先する */
export const talkLamp = (c: Call, status: Status | null, lamp: Lamp): Lamp => (lamp !== "bad" && awaitsUser(c, status) ? "ask" : lamp);

/** 知らせる異常。key は同じ異常を二度知らせないための番号だけの印、text はつまみに出す短い文（会話や報告の本文は入れない）、kind と id は何の異常か（front と handover は表の統括、call は会話、task はタスクの番号） */
export type Alert = { key: string; text: string; kind: "front" | "handover" | "call" | "task"; id: string };
/** 返答なし・結果不明の会話。返答中・終了は含まない（callState） */
const badCalls = (calls: readonly Call[]): Alert[] =>
  calls.filter((c) => c.running && callState(c).lamp === "bad").map((c) => ({ key: `call:${c.id}`, text: "返答を受け取れなかった会話がある", kind: "call", id: c.id }));
/** 異常の全部（先に知らせるものから）。つまみは先頭の文を出し、タブの印と題名も同じものから決める。チャットは含めず、「システムの異常・未処理」の一覧（noticesOf）にだけ出す。名無しはどちらにも出さず、パートナーは「チャット」のつまみと一覧で知らせる */
export function alertsOf({ status, calls, tasks }: Pick<Shown, "status" | "calls" | "tasks">): Alert[] {
  if (!status) return [];
  const { front_id: front, front_running, handover_failed } = status.supervisor;
  return [
    ...(front && !front_running ? [{ key: `front:${front}`, text: "表の統括が終了している", kind: "front" as const, id: front }] : []),
    ...(handover_failed ? [{ key: `handover:${front}`, text: "統括の交代に失敗した", kind: "handover" as const, id: front ?? "" }] : []),
    ...badCalls(calls.filter((c) => !isTalk(c) && !isPartner(c))),
    ...tasks.filter((t) => taskState(t).warn).map((t) => ({ key: `task:${t.id}:${t.past.length}`, text: "未配信の報告がある", kind: "task" as const, id: t.id })),
  ];
}
/** タブの外（タブの印・題名）で知らせてよい異常。最後の読み込みに失敗している・403 で隠している・まだ読めていないときは、今のことか分からないので null */
export const knownAlerts = (s: Pick<Shown, "status" | "calls" | "tasks" | "error" | "hidden">): Alert[] | null => (s.error || s.hidden || !s.status ? null : alertsOf(s));
/**
 * ユーザーの対応待ち（「確認が要るもの」）: ユーザー宛ての質問があるタスクと、ユーザーの返事を待っているチャットと今のパートナー、操作の許可待ち。どれも新しい順。返事と許可の両方を待つ会話は、両方に入る。
 * 件数・一覧・つまみ・タブの印・題名は、全部これで決める。切れているホストのものは前回の内容のまま残す（まだ読めていなければ空なので、status が null なら「無い」とは言わない）
 */
export type Turns = { tasks: readonly Task[]; calls: readonly Call[]; requests: readonly PermissionRequest[]; count: number };
export function turnsOf({ status, calls: all, tasks: list }: Pick<Shown, "status" | "calls" | "tasks">): Turns {
  const tasks = list.filter((t) => questionTarget(t) === "user").reverse();
  // パートナーの前の会話は、履歴を出すと一覧に入る
  const calls = all.filter((c) => awaitsReply(c) && !c.archived && (!isPartner(c) || partnerOf(c, status)?.conversation_id === c.id)).reverse();
  const requests = [...(status?.requests ?? [])].reverse();
  return { tasks, calls, requests, count: tasks.length + calls.length + requests.length };
}
/** PC 操作でユーザーの回答を待っている確認。許可して使われるのを待っているものは数えない */
export const awaitedAsks = (pc: { state: { status: { asks: readonly PcAsk[] } | null } }): readonly PcAsk[] => pc.state.status?.asks.filter((x) => !x.answer) ?? [];
/** 知らせの印。bad は異常（赤）、ask はユーザーの対応待ち（黄色） */
export type Mark = "bad" | "ask" | null;
/**
 * タブ（tab。alertchange）と、つまみ（work・ask・pc）の印。どれも、異常をユーザーの対応待ち（turnsOf と awaitedAsks）より優先する。pc は操作の確認待ちだけ。
 * work のユーザーの対応待ちはタスク、ask はチャットとパートナーの分（操作の許可を待つのも、この 2 つだけ）。ask の異常は、つながらない・返答の失敗のパートナーで、チャットの失敗は出さない。切れているホストのパートナーの分は、今のことか分からないので出さない
 */
export function marksOf(systems: readonly { state: Parameters<typeof knownAlerts>[0] }[], pcs: readonly Parameters<typeof awaitedAsks>[0][]): { tab: Mark; work: Mark; ask: Mark; pc: Mark } {
  const states = systems.map((x) => x.state);
  const turns = states.map(turnsOf);
  const asked = pcs.some((x) => awaitedAsks(x).length);
  const mark = (bad: boolean, ask: boolean): Mark => (bad ? "bad" : ask ? "ask" : null);
  const broken = states.some((x) => !x.error && (x.status?.partners_failure || x.status?.partners.some((p) => partnerState(p, x.calls.find((c) => c.id === p.conversation_id), x.status).lamp === "bad")));
  return {
    tab: mark(states.some((x) => knownAlerts(x)?.length), asked || turns.some((x) => x.count)),
    work: mark(states.some((x) => alertsOf(x).length), turns.some((x) => x.tasks.length)),
    ask: mark(broken, turns.some((x) => x.calls.length || x.requests.length)),
    pc: mark(false, asked),
  };
}

/**
 * 題名に印を付けるために比べる値（異常とユーザーの対応待ちの印を空白でつないだもの。無ければ ""）。確かめられない間は null。
 * 異常には起動の識別子を付ける（ランタイムが替わると、同じ番号が別のものになる）。ユーザーの対応待ちは再起動の後も続くので付けず、起動し直すたびに知らせない
 */
export function alertMark(s: Parameters<typeof knownAlerts>[0]): string | null {
  const alerts = knownAlerts(s);
  if (!alerts) return null;
  const { tasks, calls, requests } = turnsOf(s);
  return [...alerts.map((a) => `${s.status?.instance ?? ""}/${a.key}`), ...tasks.map((t) => `turn:${t.id}`), ...calls.map((c) => `turn:${callKey(c)}`), ...requests.map((x) => `turn:${x.id}`)].join(" ");
}
/** 前に確かめたときに無かったものがあるか。初めて読んだとき（prev が null）は、前からあるものなので偽 */
export const hasNewAlert = (prev: string | null, now: string): boolean => prev !== null && now.split(" ").some((k) => !!k && !prev.split(" ").includes(k));

/** 短い名前。無ければ、依頼の文の最初の行（見出しや箇条書きの記号は外す） */
export const taskTitle = (t: Pick<Task, "request" | "short">): string => t.short || (t.request.split("\n").find((x) => x.trim()) ?? "").replace(/^\s*(#+|[-*+])\s+/, "").trim();

export const isWorker = (c: Pick<Call, "role">): boolean => c.role === "worker" || c.role === "reviewer";
export const workersOf = (t: Pick<Task, "id">, calls: readonly Call[]): Call[] => calls.filter((c) => c.task_id === t.id);

/** タスクの行から開く会話: 担当の統括。止まっていれば表の統括。どちらも一覧に無ければ null */
export const leadOf = (t: Pick<Task, "supervisor_id">, calls: readonly Call[], front: string | null | undefined): string | null =>
  calls.find((c) => c.running && c.role === "supervisor" && c.id === t.supervisor_id)?.id ?? calls.find((c) => c.id === front)?.id ?? null;

export const isCancelled = (t: Pick<Task, "work">): boolean => t.work.stage === "cancelled";

/**
 * タスクの様子。warn は担当がまだ見ていない報告で、一覧とつまみの警告は全部これを使う。配信の記録（delivered）が無くても、今の担当が受領したものと、
 * 差し戻したもの（担当が見た報告でなければ、ランタイムが差し戻しを断る）は見ている。差し戻した後は、前の報告でなく進み具合を出す
 */
export function taskState(t: Task): { word: string; warn: boolean } {
  if (t.completed) return { word: isCancelled(t) ? "取りやめ" : "完了", warn: false };
  const received = t.receiver_id === t.supervisor_id;
  if (t.report && !t.delivered && !received && !t.reopened) return { word: "報告が未配信", warn: true };
  if (t.report && !t.reopened) return { word: received ? "報告を受領" : "報告済み", warn: false };
  return { word: t.progress ? `${t.progress.current}/${t.progress.total}` : "", warn: false };
}

const STAGES: Readonly<Record<string, string>> = { waiting: "待ち", working: "実行中", reviewing: "確認中", merging: "マージ待ち", delivering: "配信中" };
/** 未完了のタスクの段階（分からなければ ""）。開始の操作をせずに進めたタスクは waiting のままなので、進捗か報告があれば「開始待ち」と決めつけない */
export function stageWord(t: Task): string {
  const { stage } = t.work;
  return t.completed || (stage === "waiting" && (t.progress || t.report)) ? "" : (STAGES[stage] ?? "");
}
/** 判断・承認を待っている内容（待っていなければ ""） */
export const questionOf = (t: Task): string => (t.completed ? "" : t.work.question.trim());
/** 判断・承認の回答を待つ相手。待っていなければ null。不明（null）と知らない値は unknown で、本文や担当の番号からは推測しない */
export type QuestionTarget = "user" | "supervisor" | "unknown";
export function questionTarget(t: Task): QuestionTarget | null {
  const target = t.work.question_target;
  return !questionOf(t) ? null : target === "user" || target === "supervisor" ? target : "unknown";
}
/** 開始の前に待っている依存先。マージが済んだもの（配信中と完了）は待たない。取りやめたものは、依存を見直すまで開始できない */
export const waitsFor = (t: Task, tasks: readonly Task[]): string[] =>
  stageWord(t) === STAGES.waiting ? t.work.after_task_ids.filter((n) => !["delivering", "done"].includes(tasks.find((x) => x.id === n)?.work.stage ?? "")) : [];
/** 同じものを続けて読めなかったら諦める回数。つなぎ直すか、行を開き直すまで読まない */
const TRIES = 3;
/** コマンドの詳細を、続けて読めなかった回数（番号ごと） */
export type Tries = Readonly<Record<number, number>>;
export const gaveUp = (tries: Tries, n: number): boolean => (tries[n] ?? 0) >= TRIES;
/**
 * ワーカーかレビュワーの、同じタスク・同じ役割の別の会話が後から起動か再開していて、残りを引き継いだかもしれないか。
 * 番号の順は再開を表さないので、最後の起動の順で比べる。先に起動して並行している会話は、引き継いだとはみなさない
 */
export const succeeded = (c: Call, calls: readonly Call[]): boolean => isWorker(c) && calls.some((x) => x.id !== c.id && x.role === c.role && x.task_id === c.task_id && x.started_event_id >= c.started_event_id);
type Left = NonNullable<Call["left"]>;
/** 残った発言の様子。AI に渡す前に会話が終わったものは「未処理」 */
export const leftWord = (m: Left["first"]): string => (m.status === "unknown" ? "結果不明" : m.started_at ? "返答なし" : "未処理");
/** 返答を得られなかった発言の残る、終了した会話（新しい順）。片付いたと分かるもの（アーカイブしたチャット・終わったタスクのワーカー）と、交代した統括（後任に伝わったかが API で分からない）と、名無しとパートナーは除く */
export const endedCalls = ({ status, calls, tasks }: Pick<Shown, "status" | "calls" | "tasks">): { call: Call; first: Left["first"]; count: number }[] =>
  calls
    .flatMap((c) => {
      if (!c.left || c.running || c.archived || isAnon(c) || isPartner(c) || c.waiting_message_ids.length) return [];
      const open = c.role === "supervisor" ? c.id === status?.supervisor.front_id : !isWorker(c) || tasks.some((x) => x.id === c.task_id && !x.completed);
      return open ? [{ call: c, ...c.left }] : [];
    })
    .reverse();

/**
 * 「システムの異常・未処理」の一覧。ユーザーの対応待ち（turnsOf）は入れない。異常と未配信の報告は、つまみやタブの印と同じ判定（knownAlerts）を使い、確かめられない間は null（「無い」とは言わない）。
 * chats は返答なし・結果不明のチャット（アーカイブしたものは除く。つまみやタブの印では知らせない。並びはチャットの欄と同じ新しい順）、questions は統括か宛先不明の判断・承認を待つタスク（questionTarget で分ける）、unstarted は開始待ちと記録され、ワーカーの会話も無いタスク。どれも新しい順。
 * lost は、どの会話にもまだ知らせていない結果不明のコマンド、ended は返答を得られなかった発言の残る終了した会話。
 * unsure は、後から起動した同じ役割の会話が残りを引き継いだかもしれず、片付いたか分からない会話の数で、count には入れない
 */
export type Notices = { alerts: readonly Alert[]; chats: readonly Alert[]; questions: readonly Task[]; reports: readonly Task[]; unstarted: readonly Task[]; lost: readonly number[]; ended: ReturnType<typeof endedCalls>; count: number; unsure: number };
export function noticesOf(s: Parameters<typeof knownAlerts>[0] & Pick<Shown, "jobs">): Notices | null {
  const known = knownAlerts(s);
  if (!known) return null;
  const alerts = known.filter((a) => a.kind !== "task");
  const chats = badCalls(s.calls.filter((c) => c.role === "chat" && !c.archived).reverse());
  const late = new Set(known.filter((a) => a.kind === "task").map((a) => a.id));
  const tasks = [...s.tasks].reverse();
  const questions = tasks.filter((t) => questionOf(t) && questionTarget(t) !== "user");
  const reports = tasks.filter((t) => late.has(t.id));
  // 依存先が進んでいる間は、待つだけでよい
  const waiting = (t: Task) => {
    const waits = waitsFor(t, s.tasks);
    return waits.length > 0 && !waits.some((n) => s.tasks.some((x) => x.id === n && isCancelled(x)));
  };
  const unstarted = tasks.filter((t) => stageWord(t) === STAGES.waiting && !questionOf(t) && !workersOf(t, s.calls).length && !waiting(t));
  const lost = Object.values(s.jobs).flatMap((x) => (x.state === "unknown" ? [x.id] : [])).reverse();
  const left = endedCalls(s);
  const ended = left.filter((x) => !succeeded(x.call, s.calls));
  return { alerts, chats, questions, reports, unstarted, lost, ended, count: alerts.length + chats.length + questions.length + reports.length + unstarted.length + lost.length + ended.length, unsure: left.length - ended.length };
}

/** 再起動待ちの、予約の時刻（分からなければ null）と、終わるのを待っているコマンドの番号。待っていなければ null */
export const restartWait = (status: Status | null, jobs: Jobs): { at: string | null; jobs: readonly number[] } | null =>
  status?.restarting ? { at: status.restarting_at, jobs: Object.values(jobs).flatMap((x) => (x.state === "running" ? [x.id] : [])) } : null;
