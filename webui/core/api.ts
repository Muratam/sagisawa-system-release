/**
 * 鷺沢システムの API（/api/v1）を、画面の Web サーバー（runtime/web/readme.md）の中継で呼ぶ。応答の形とコードはランタイムのまま。
 * 型はランタイムの runtime/api/spec.py の書き写しで、画面が使う項目だけ
 */
import { BASE } from "./base.ts";

const API = new URL("api/", BASE).href;
/** instance を付けると、ランタイムが別の起動に替わっていれば、操作する前に 409 で断る（書き込みでは必須） */
const INSTANCE = "X-Sagisawa-Instance";

/**
 * 別の機械（中継の peers/<名前>）のランタイムの識別子は、画面の中では「<名前>/<32 桁>」の形で持つ。どの要求の行き先も、ここから決める。
 * 番号（C1 など）は機械ごとに別なので、識別子と組で渡すかぎり、ほかの機械の同じ番号には届かない。このサーバーのものは前に何も付けない
 */
export const machineOf = (instance: string): string => instance.slice(0, Math.max(0, instance.indexOf("/")));
const baseOf = (machine: string) => API + (machine ? `peers/${encodeURIComponent(machine)}/v1` : "v1");
/** 要求の行き先と、ランタイムに渡す識別子のヘッダ */
export function routeOf(instance: string): { base: string; headers: Record<string, string> } {
  const own = instance.slice(instance.indexOf("/") + 1);
  return { base: baseOf(machineOf(instance)), headers: own ? { [INSTANCE]: own } : {} };
}

/** この画面から起動を頼める AI。中継が受け付ける名前と同じ */
export type Provider = "claude" | "codex" | "agy";
/**
 * resumable は再開に必要な記録があるか（終了した会話だけ真になる。AI の側の記録が消えていれば、真でも再開できない）、writable は稼働中で画面から操作できるか（ランタイムの中で起動した会話は偽）、updated_at は発言の受付・開始・終了のうち最新の時刻（発言が無ければ null）。link は会話の識別子（再起動の後も同じで、番号が別の会話に振り直されたら違う値になる。宛先を見分けるだけで、書き込みには instance が要る）、archived はチャットの一覧での印。title はチャットと統括の最初の発言の 1 行目（発言が無ければ null。ワーカーとレビュワーではいつも null）、ending は終わり方（failed は AI の接続が自分から終わった。稼働中か不明なら null）、activity は AI の接続の様子（asleep は応答を終えて休止中のチャットで、発言を送れば自動で復帰する。waking は復帰中、awake は動作中、終了した会話は null。休止中と復帰中も running と writable は真）。needs_user はユーザーの確認や操作を待っているチャットか（点灯も消灯もランタイムが決める）。
 * waiting_message_ids は返答を待っている発言の番号、bad は最後に終わった返答が得られなかったか（failed は失敗、unknown は AI に渡した後の中断で結果が不明。ユーザーの中断は数えない）、left は終わった会話に残った、返答を得られなかったユーザーの発言（first は最初の 1 件）。
 * active_at は最後に出来事のあった時刻、changed_event_id は休止と復帰を除く最後の変化の番号（増えたら、履歴・添付・設定を読み直す）、started_event_id は最後の起動か再開の番号、settled は最後の設定の変更の結果（event_id はその番号）、task_id と task はワーカーとレビュワーの担当タスクの番号と内容、partner_id はパートナーの個体の id（ほかの役割では、どれも null）
 */
export type Call = { id: string; task_id: string | null; partner_id: string | null; role: string; provider: string; running: boolean; message_count: number; resumable: boolean; model: string; effort: string; writable: boolean; updated_at: string | null; link: string; archived: boolean; title: string | null; ending: "finished" | "stopped" | "failed" | null; activity: "awake" | "asleep" | "waking" | null; needs_user?: boolean; waiting_message_ids: readonly number[]; bad: "failed" | "unknown" | null; left: { count: number; first: Pick<Message, "id" | "status" | "reason" | "resets_at" | "received_at" | "started_at"> } | null; active_at: string | null; changed_event_id: number; started_event_id: number; settled: { event_id: number; ok: boolean } | null; task: { title: string; supervisor_id: string } | null };
/** AI ごとの能力。http は画面から起動・再開できるか、switch はモデルの変更が次の発言から（next）か再開時だけ（restart）か。steer は返答中の追加指示 */
export type Capability = { provider: string; http: boolean; logged_in: boolean; tools: string[]; switch: "next" | "restart"; accepts_images: boolean; steer: boolean };
/** 選べるモデル。default は、画面に出す候補（Selection）では、選んでいたエフォートがそのモデルに無いときに選ぶ値 */
export type Model = { id: string; name: string; efforts: string[]; resolved: string; default: string };
/** モデルとエフォート。"" は、変更では今のまま、再開では前回のまま */
export type Choice = { model: string; effort: string };
/** 画面に出す候補と、開いたときに選ぶ値（会話が無ければ新しいチャットの既定、会話では今の値。分からなければ ""）。どのモデルとエフォートをどの順に出すかは、ランタイムが決める */
export type Selection = Choice & { models: Model[] };
/** 会話が無くても読める、AI ごとの最後に取得できたモデル（models と fetched_at の null は未取得）。checking は取得中、failed は最後の取得の失敗で、models は前の控え。selection は、未取得でも既定のモデルが入る */
export type Catalog = { provider: string; models: Model[] | null; selection: Selection; fetched_at: string | null; checking: boolean; failed: boolean };
/** used は 0〜1 */
export type Limit = { name: string; used: number; resets_at: string | null };
/** model・effort は指定した値。effective は AI から最後に届いた値で、届いていない項目は "" か null（終了した会話は全体が null）。models は、取得中か終了した会話なら null、取得できなければ空。selection は終了した会話でも入る */
export type Settings = Choice & { conversation_id: string; effective: (Choice & { context_used: number | null; context_max: number | null; limits: Limit[] }) | null; models: Model[] | null; selection: Selection };
export type MessageStatus = "pending" | "completed" | "failed" | "unknown";
/**
 * 発言の種類と参照先。ランタイムが付けるもので、送り手は metadata を直接指定できない。画面では kind で種類を見分ける。
 * kind がないのはほかの会話からの発言で、needs_user は統括がユーザーに確認や操作を求めている印。未知の kind の通知は、題を付けず「通知」とだけ出す。
 * reply の failure と unrevived の reason では、返答が中断されたときは interrupted、返答を受け取れなかったときは lost が入る。
 * 会話の復帰に失敗したときは unrevived の reason に wake が入る。
 * job の label はコマンドの説明の写しで、表示にだけ使う。過去の履歴を変換した発言では、? の付いた項目が欠けることがある。
 */
export type Metadata =
  | { kind?: undefined; needs_user?: boolean }
  | { kind: "reply"; conversation_id: string; failure?: string }
  | { kind: "report"; task_id: string }
  | { kind: "result"; task_id: string; cancelled?: boolean }
  | { kind: "job"; job_id: number; returncode: number; label?: string }
  | { kind: "long_job"; job_id?: number; conversation_id?: string; minutes?: number }
  | { kind: "available"; task_id: string; action: "start" | "resume" }
  | { kind: "boot" }
  | ({ kind: "permission"; request_id: string; result: "allowed" | "denied" } & Permission)
  | { kind: "unrevived"; conversation_id?: string; reason?: string }
  | { kind: "brief" }
  | { kind: "handover"; stage: "prepare" | "ask" | "cancelled"; successor_id?: string }
  | { kind: "peer_request"; host: string; conversation_id: string }
  | { kind: "peer_reply"; host: string; conversation_id?: string; failed?: boolean };
/** Chrome か Computer Use でユーザーの許可が要る操作。host は操作先のホスト、target_name はサイトかアプリ、needs は必要な許可（act は重要操作の 1 回だけ、upload はファイルを渡す、stream はタブの配信を始めるために拡張のアイコンを押す。tabs・history・apps・installed_apps は一覧、attach は未割当のタブかウインドウの、1 回だけの取得）、action は act と upload の短い説明か、取得の条件 */
export type Permission = { feature: "chrome" | "computer_use"; host: string; target_name: string; needs: "read" | "operate" | "act" | "upload" | "stream" | "tabs" | "history" | "apps" | "installed_apps" | "attach"; action: string | null };
/** ユーザーの回答を待っている許可の確認。conversation_id は依頼元の会話、at はできた時刻。許可と拒否は、操作先のホストの PcAsk（request_ids にこの id があるもの）に答える */
export type PermissionRequest = Permission & { id: string; conversation_id: string; at: string };
/** AI が自分の返答に付ける印。needs_user はユーザーの確認や操作が必要なときに付ける */
export type ResponseMetadata = { needs_user?: boolean };
/**
 * status の unknown は、AI に渡した後に接続が切れて、処理したかどうか分からない。started_at は AI に渡した時刻（順番待ちなら null）。
 * reason は返答を得られなかった理由（interrupted は返答だけの中断で、この画面に中断の操作があった頃の記録にも残る、wake は休止からの復帰の失敗で、AI には渡っていない）、step_count は経過の件数。
 * resets_at は、利用枠の上限（limit）で失敗したときに AI が伝えた復旧時刻。分からなければ null。
 * sender_id はほかの会話からの依頼の送り元、reply はその返答を送り元に戻したか（missed は届いていない、unneeded は戻さない返答。依頼でなければ null）。
 * has_added は、AI に渡すときに文（再開・復帰の知らせや、添付の名前と保存先）を添えたか。文は getAdded で読む。
 * extra は、経過に追加指示か遅れた返答があるか（履歴には出ないので、開いたら経過も読む）。
 * metadata と response_metadata は、それぞれ中身が空なら項目ごと省く。
 */
export type Message = { id: number; source: "user" | "system"; text: string; status: MessageStatus; answer: string | null; received_at: string; started_at: string | null; finished_at: string | null; reason: string | null; step_count: number; resets_at: string | null; sender_id: string | null; has_added: boolean; extra: boolean; reply: { state: "waiting" | "returned" | "missed" | "unneeded" } | null; metadata?: Metadata; response_metadata?: ResponseMetadata };
/**
 * 経過の 1 件。text は途中の文、tool はツール（text は AI が書いた説明。コマンドの入力と出力は無い）、steer は返答中の追加指示、late は返答を閉じた後に届いた文。
 * state の unknown は終わりを見届けられなかったもの。job_id があれば、入力と出力をその番号で読める。detail は、届いたままの入出力の記録があるか（getDetail で読む）
 */
export type Step = { id: number; kind: "text" | "tool" | "steer" | "late"; state: "running" | "done" | "failed" | "unknown"; at: string; ended_at: string | null; text: string; tool: string; background: boolean; returncode: number | null; job_id: number | null; detail?: boolean };
/** 1 つの発言への返答の経過。draft は生成中か、返答になるか決まっていない最後の文、omitted_count は上限を超えて残さなかった件数、hidden_count はそのうち入出力の記録があるツールの件数（getHidden で並べる） */
export type Progress = { conversation_id: string; message_id: number | null; status: MessageStatus | null; draft: string; steps: Step[]; omitted_count: number; hidden_count: number; response_metadata?: ResponseMetadata };
/** ツールの実行の記録の一部。data は JSON Lines（base64）で、文字の途中で切れることがある。open は続きが届き得るか、lost_count は保存できず記録にも載っていない件数 */
export type DetailPart = { data: string; next_offset: number; more: boolean; open: boolean; lost_count: number };
export type Hidden = { items: { id: number; tool: string; at: string | null }[]; more: boolean };
/** instance はランタイムの起動ごとに変わる。会話・タスク・コマンドの番号はこれと組で扱う。restarting_at は再起動を予約した時刻、partners_failure はパートナーの設定の全体を読めない理由。requests は回答を待っている許可の確認（古い順）。user は連携していなければ null。pc_revision は PC 操作の状態（getPcStatus）が変わるたびに増える番号で、この機能を知らない版のランタイムには無い */
export type Status = { instance: string; restarting: boolean; restarting_at: string | null; supervisor: Supervisor; partners: readonly Partner[]; partners_failure: string | null; requests: readonly PermissionRequest[]; user: User | null; pc_revision?: number };
/** ユーザーを表す GitHub のアカウント。icon は画像の版（無ければ null） */
export type User = { login: string; icon: string | null };
/** 設定にあるパートナー（設定順）。conversation_id は今の会話（まだ無ければ null）、starting は新しい会話を用意しているか、failure はつながらない理由（無ければ null）、icon は画像の版（無ければ null） */
export type Partner = { id: string; name: string; conversation_id: string | null; starting: boolean; failure: string | null; icon: string | null };
/** 実行中のコマンドと、どの会話にもまだ知らせていない結果不明のコマンド。conversation_id は起動元（ランタイムが実行したものは null） */
export type Job = { id: number; state: "running" | "unknown"; conversation_id: string | null; description: string; started_at: string | null };
/** 今の状態。whole なら全体で、違えば前に読んだ番号（event_id）の後に変わった会話とタスクだけ。jobs はいつも全部 */
export type Overview = Status & { event_id: number; whole: boolean; jobs: readonly Job[]; conversations: readonly Call[]; tasks: readonly Task[] };
/** 表の統括。handover は進行中の交代（preparing は後任の準備、noting は前任の引き継ぎを待つ間）、handover_failed は今の表の交代の失敗、start_failure は使える AI がなく最初の統括を起動できない理由と直し方（1 件につき 1 行）、next_provider は次の交代で新しく起動する統括の AI（表が無ければ null） */
export type Supervisor = { front_id: string | null; front_running: boolean; handover: { successor_id: string; stage: "preparing" | "noting" } | null; handover_failed: boolean; start_failure: string | null; next_provider: string | null };
/** 最終報告。supervisor_id は受け付けたときの担当（宛先）で、後で担当が替わっても変わらない。round は差し戻しを挟んだ何回目か（1 から） */
export type Report = { supervisor_id: string; text: string; round: number };
/**
 * 作業の条件と段階。places は登録プロジェクトと中のパス（空なら全体）、after_task_ids は先にマージまで終わるのを待つタスク、question は判断・承認を待っている内容（待っていなければ ""）、question_target はその回答を待つ相手（user はユーザー、supervisor は担当の統括、null は不明）。
 * stage は waiting・working・reviewing・merging・delivering・done・cancelled。開始の操作をせずに進めたタスクは、進捗や報告があっても waiting のまま
 */
export type Work = { stage: string; question: string; question_target: string | null; places: { project: string; paths: string[] }[]; after_task_ids: string[]; branch: string };
/**
 * progress.current は今の手順の番号（1 から total）。delivered は最終報告を宛先の統括に渡し終えたか、receiver_id は報告を読んだと記録した統括（無ければ null）、reopened は差し戻して次の報告を待っているか、past は差し戻した前の報告（古い順）。
 * active_at は最後に出来事のあった時刻、wanted は開始か再開を断られて、できるようになるのを待っているか。取りやめも completed で、work.stage が cancelled になる。short は短い名前（付けていなければ null）
 */
export type Task = {
  id: string;
  request: string;
  short: string | null;
  supervisor_id: string;
  completed: boolean;
  work: Work;
  delivered: boolean;
  progress: { current: number; total: number; description: string } | null;
  report: Report | null;
  receiver_id: string | null;
  reopened: boolean;
  past: { report: Report; delivered: boolean; receiver_id: string | null }[];
  wanted: boolean;
  active_at: string | null;
};
/**
 * コマンドの詳細。failed は起動の失敗（コマンドは動いていない）で、動いたコマンドは終了コードが 0 でなくても finished。unknown はランタイムの異常終了で結果が分からない。
 * description は AI が付けた説明、command は入力の全文（記録が無ければ null）。conversation_id は起動元の会話（ランタイムが実行したものと、記録が無いものは null）。
 * finished_at は、failed では起動に失敗した時刻。時刻は古い記録では null のことがある。size は今までの出力のバイト数（ファイルが無ければ null）。
 * stopped_by の restart は、再起動の予約で止めたもの（state は finished、returncode は -9）
 */
export type JobState = "starting" | "running" | "finished" | "failed" | "unknown";
export type JobDetail = { id: number; returncode: number | null; state: JobState; description: string; command: string | null; conversation_id: string | null; started_at: string | null; finished_at: string | null; size: number | null; stopped_by: "restart" | null };
/** data は出力の一部（base64）。続きは next_offset から読む。文字の途中で切れることがある */
export type Output = { job_id: number; returncode: number | null; more: boolean; next_offset: number; data: string };
/** 会話のファイル。type はランタイムが中身から決めたもの。message_ids は添付した発言か、AI が渡したときに答えていた発言（どちらでもなければ空） */
export type FileInfo = { id: string; conversation_id: string; source: "user" | "ai"; name: string; size: number; type: string; received: number; ready: boolean; message_ids: number[] };
export type FilePart = { id: string; data: string; next_offset: number; more: boolean };
export type Receipt = { conversation_id: string; message_id: number };

/** 応答のコード。0 は応答が無い（通信の失敗・時間切れ） */
export class SystemError extends Error {
  readonly status: number;
  /** ログインが切れた（JSON でない応答） */
  readonly relogin: boolean;
  /** ランタイムが応答に付けた理由の語（無ければ ""） */
  readonly reason: string;
  constructor(message: string, status: number, relogin = false, reason = "") {
    super(message);
    this.status = status;
    this.relogin = relogin;
    this.reason = reason;
  }
}

export const asError = (e: unknown): SystemError => (e instanceof SystemError ? e : new SystemError(e instanceof Error ? e.message : String(e), 0));

/** 断られたことがはっきりしている（ランタイムが受け付けていない）か。ほかは届いているかもしれないので、送り直しを勧めない */
export const refused = (e: SystemError): boolean => e.relogin || (e.status >= 400 && e.status < 500 && e.status !== 408);

const GET_MS = 15_000;
/** 量の多い読み取り（今の状態・会話の一覧）は、遅い回線では GET_MS に収まらないことがある。何も届かない時間で打ち切り、全体は BULK_MS まで待つ */
const STALL_MS = 20_000;
const BULK_MS = 180_000;
/** 起動と再開は、AI の起動をランタイムが待つ */
const POST_MS = 60_000;

/**
 * 別の機械への同時の要求。中継の上限（全部の機械で 12）を、ほかのタブや端末と分け合う。超えた分は、断られないようにここで待つ。
 * 枠は機械ごとに等しく分ける。1 台の応答が遅れて枠が埋まっても、ほかの機械の枠は減らない
 */
const AWAY_MAX = 8;
const AWAY_EACH = 5;
const queues = new Map<string, { busy: number; waits: (() => void)[] }>();
const roomEach = () => Math.max(1, Math.min(AWAY_EACH, Math.floor(AWAY_MAX / queues.size)));
export async function inTurn<T>(machine: string, run: () => Promise<T>): Promise<T> {
  if (!machine) return run();
  const q = queues.get(machine) ?? { busy: 0, waits: [] };
  queues.set(machine, q);
  if (q.busy >= roomEach()) await new Promise<void>((go) => q.waits.push(go));
  else q.busy++;
  try {
    return await run();
  } finally {
    q.busy--;
    // 場所を先に取ってから渡す。起きるまでの間に、ほかの要求に取られない
    if (q.busy < roomEach()) {
      const next = q.waits.shift();
      if (next) {
        q.busy++;
        next();
      }
    }
  }
}

/** 本文を最後まで読む。届くたびに beat を呼ぶ */
async function textOf(r: Response, beat: () => void): Promise<string> {
  const reader = r.body?.getReader();
  if (!reader) return r.text();
  const decoder = new TextDecoder();
  let text = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) return text + decoder.decode();
    beat();
    text += decoder.decode(value, { stream: true });
  }
}

/** init.signal でも止められる。stall があれば、その間何も届かないときにも打ち切る */
async function call<T>(url: string, init: RequestInit, ms: number, stall?: number): Promise<T> {
  let r: Response;
  let body: unknown;
  let json: boolean;
  const stalled = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  const beat = () => {
    clearTimeout(timer);
    timer = setTimeout(() => stalled.abort(new DOMException("", "TimeoutError")), stall);
  };
  try {
    if (stall) beat();
    // API は転送しない。転送はログインの画面へのもので、追うと別のサイトに着いて通信の失敗と見分けられず、別のタブで進めているログインも乱す
    r = await fetch(url, { ...init, redirect: "manual", cache: "no-store", credentials: "same-origin", signal: AbortSignal.any([AbortSignal.timeout(ms), stalled.signal, ...(init.signal ? [init.signal] : [])]) });
    json = /^application\/json\b/i.test(r.headers.get("content-type") ?? "");
    if (json) body = stall ? JSON.parse(await textOf(r, beat)) : await r.json();
  } catch (e) {
    throw new SystemError(e instanceof DOMException && e.name === "TimeoutError" ? "応答が時間内に来ない" : "応答を受け取れない", 0);
  } finally {
    clearTimeout(timer);
  }
  if (!json) {
    if (r.status >= 500) throw new SystemError(`中継が応答しない（${r.status}）`, r.status);
    throw new SystemError("ログインが切れた", r.status, true);
  }
  const { error, reason } = (body ?? {}) as { error?: unknown; reason?: unknown };
  if (!r.ok) throw new SystemError(typeof error === "string" && error ? error : `失敗（${r.status}）`, r.status, false, typeof reason === "string" ? reason : "");
  return body as T;
}

const get = <T>(path: string, instance: string, signal?: AbortSignal) => {
  const { base, headers } = routeOf(instance);
  return inTurn(machineOf(instance), () => call<T>(base + path, { signal, headers }, GET_MS));
};
/** 量の多い読み取り */
const getBulk = <T>(path: string, instance: string) => {
  const { base, headers } = routeOf(instance);
  return inTurn(machineOf(instance), () => call<T>(base + path, { headers }, BULK_MS, STALL_MS));
};
/** 一覧の応答（{"items": [...]}）の中身 */
const items = async <T>(list: Promise<{ items: T[] }>): Promise<T[]> => (await list).items;
const at = (id: string) => `/conversations/${encodeURIComponent(id)}`;

/** 直接つないだ別のホスト。off は接続を止めている側（self は手元、peer は相手）。disconnected_at は最後に切れた時刻（接続中か、分からなければ null）、failure はつながっていない理由 */
export type Peer = { name: string; connected: boolean; off: "self" | "peer" | null; disconnected_at: string | null; failure: string | null };
/** name はこのホストの名前（通信の設定がなければ null） */
export type Peers = { name: string | null; items: Peer[] };
export const getPeers = (signal: AbortSignal) => call<Peers>(`${API}peers`, { signal }, GET_MS);

/** machine は別の機械の名前（このサーバーなら ""）。応答の instance に機械の名前を付け、以後の要求の行き先にする */
const first = (machine: string): string => machine && `${machine}/`;
const named = <T extends { instance: string }>(machine: string, x: T): T => ({ ...x, instance: first(machine) + x.instance });
export const getStatus = async (machine: string): Promise<{ instance: string }> => named(machine, await get<{ instance: string }>("/status", first(machine)));
/** 前に読んだ所。これより後に変わった分を読む */
export type From = { instance: string; event_id: number };
/** from が無ければ全体を読む。from のランタイムが起動し直していれば 409 */
export const getOverview = async (machine: string, from: From | null): Promise<Overview> => named(machine, await getBulk<Overview>(`/overview${from ? `?after=${from.event_id}` : ""}`, from?.instance ?? first(machine)));
/** 中継が一度に受け付ける番号の数。超える分は全部の会話を読む */
const IDS_MAX = 200;
/** ids が無ければ全部。無い番号は応答に入らない */
export const getCalls = (instance: string, ids: readonly string[] = []) => items(getBulk<{ items: Call[] }>(`/conversations${ids.length && ids.length <= IDS_MAX ? `?ids=${ids.join()}` : ""}`, instance));
export const getMessages = (instance: string, id: string) => items(get<{ items: Message[] }>(`${at(id)}/messages`, instance));
/** AI に渡したツールの定義。name と description のほかの項目（引数など）は AI ごとに違う */
export type Tool = { name: string; description: string };
/** AI に渡した指示文の全文・ツールの定義・ユーザーの発言の前に毎回付ける文。記録が無ければ null */
export type Given = { text: string | null; tools: Tool[] | null; mark: string | null };
export const getPrompt = (instance: string, id: string) => get<Given>(`${at(id)}/prompt`, instance);
/** owner はアイコンの持ち主の経路（partners/<id> か user）、data は画像（base64） */
export const getIcon = (instance: string, owner: string) => get<{ type: string; data: string }>(`/${owner}/icon`, instance);
/** 発言に添えて AI に渡した文。渡した順 */
export const getAdded = (instance: string, id: string, message: number) => items(get<{ items: string[] }>(`${at(id)}/messages/${message}/added`, instance));
export const getDetail = (instance: string, id: string, message: number, step: number, offset: number) => get<DetailPart>(`${at(id)}/messages/${message}/steps/${step}/data?offset=${offset}`, instance);
/** 記録のうち、長いので分けて残した文字列 */
export const getBlob = (instance: string, id: string, blob: string, offset: number) => get<DetailPart>(`${at(id)}/blobs/${blob}?offset=${offset}`, instance);
export const getHidden = (instance: string, id: string, message: number, after: number) => get<Hidden>(`${at(id)}/messages/${message}/steps?after=${after}`, instance);
export const getCapabilities = (instance: string) => items(get<{ items: Capability[] }>("/capabilities", instance));
/** 控えを読むだけで、取得は始めない */
export const getCatalog = (instance: string) => items(get<{ items: Catalog[] }>("/models", instance));
export const getSettings = (instance: string, id: string) => get<Settings>(`${at(id)}/settings`, instance);
/** message はいつも指定し、読む間に次の発言へ移っても取り違えない */
export const getProgress = (instance: string, id: string, message: number, signal?: AbortSignal) => get<Progress>(`${at(id)}/messages/${message}/progress`, instance, signal);
/** どの状態でも読める */
export const getJob = (instance: string, n: number) => get<JobDetail>(`/jobs/${n}`, instance);
export const getOutput = (instance: string, n: number, offset: number) => get<Output>(`/jobs/${n}/output?offset=${offset}`, instance);
export const getFiles = (instance: string, id: string) => items(get<{ items: FileInfo[] }>(`${at(id)}/attachments`, instance));
export const getFile = (instance: string, file: string, signal: AbortSignal) => get<FileInfo>(`/attachments/${encodeURIComponent(file)}`, instance, signal);
export const getPart = (instance: string, file: string, offset: number, signal: AbortSignal) => get<FilePart>(`/attachments/${encodeURIComponent(file)}/data?offset=${offset}`, instance, signal);

/** to は、識別子に付いた機械の名前（このサーバーなら ""） */
export type Post = { to: string; path: string; init: { method: "POST" | "PUT"; headers: Record<string, string>; body: string } };
const toPost = (path: string, instance: string, body: object, method: "POST" | "PUT" = "POST"): Post => ({ to: machineOf(instance), path, init: { method, headers: { "Content-Type": "application/json", ...routeOf(instance).headers }, body: JSON.stringify(body) } });

/** 指定した項目だけ */
const chosen = ({ model, effort }: Choice): Partial<Choice> => ({ ...(model ? { model } : {}), ...(effort ? { effort } : {}) });

/** 書き込みの要求の組み立て（通信しない）。instance は、相手（会話など）を読んだときのもの。この画面から起動できるのはチャットだけ */
export const startPost = (instance: string, provider: Provider, pick: Choice): Post => toPost("/conversations", instance, { role: "chat", provider, ...chosen(pick) });
/** 前と同じ番号・履歴で続ける。発言は送らない。指定しない項目は付けず、前回の設定のままにする */
export const resumePost = (instance: string, id: string, pick: Choice): Post => toPost(`${at(id)}/resume`, instance, chosen(pick));
export const settingsPut = (instance: string, id: string, { model, effort }: Choice): Post => toPost(`${at(id)}/settings`, instance, { model, effort }, "PUT");
/** files は、この会話に送り終えたファイルの id。無ければ項目ごと付けない */
export const messagePost = (instance: string, id: string, text: string, files: readonly string[] = []): Post => toPost(`${at(id)}/messages`, instance, files.length ? { text, file_ids: files } : { text });
/** message は画面に出ている返答中の発言。返答がもう終わっていれば、ランタイムが何もせずに断る（次の返答には作用しない） */
export const steerPost = (instance: string, id: string, message: number, text: string): Post => toPost(`${at(id)}/steer`, instance, { message_id: message, text });
export const filePost = (instance: string, id: string, name: string, size: number): Post => toPost(`${at(id)}/attachments`, instance, { name, size });
/** data は offset からの中身（base64） */
export const partPut = (instance: string, file: string, offset: number, data: string): Post => toPost(`/attachments/${encodeURIComponent(file)}/data`, instance, { offset, data }, "PUT");
/** この AI のモデルの取得だけを始める。refresh が無ければ、控えが無いか 1 日以上前のときだけ取得する */
export const catalogPost = (instance: string, provider: string, refresh: boolean): Post => toPost("/models", instance, refresh ? { provider, refresh } : { provider });
/** 次の交代で新しく起動する統括の AI。動いている会話は変わらない */
export const nextPut = (instance: string, provider: string): Post => toPost("/supervisor/next", instance, { provider }, "PUT");
/** パートナーの新しい会話を始める。前の会話は記録に残る。応答は受付だけで、替わったかは一覧の conversation_id で見る */
export const renewPost = (instance: string, partner: string): Post => toPost(`/partners/${encodeURIComponent(partner)}/conversation`, instance, {});
/** 許可の確認を待つのをやめる。許可の設定は変わらない */
export const cancelPost = (instance: string, request: string): Post => toPost(`/permission-requests/${encodeURIComponent(request)}/cancel`, instance, {});
/** チャットの一覧での印だけを変える。終了も削除もしない */
export const archivePut = (instance: string, id: string, archived: boolean): Post => toPost(`${at(id)}/archive`, instance, { archived }, "PUT");

const post = <T>(p: Post, signal?: AbortSignal) => inTurn(p.to, () => call<T>(baseOf(p.to) + p.path, { ...p.init, signal }, POST_MS));
export const startCall = (instance: string, provider: Provider, pick: Choice) => post<Call>(startPost(instance, provider, pick));
export const resumeCall = (instance: string, id: string, pick: Choice) => post<Call>(resumePost(instance, id, pick));
/** 応答は受付の時点の値で、変わった後の値ではない。結果は会話の settled で届く */
export const changeSettings = (instance: string, id: string, pick: Choice) => post<Settings>(settingsPut(instance, id, pick));
export const sendMessage = (instance: string, id: string, text: string, files: readonly string[]) => post<Receipt>(messagePost(instance, id, text, files));
/** 応答は受付だけ。伝わったかは、経過で見る */
export const steerReply = (instance: string, id: string, message: number, text: string) => post<Receipt & { step_id: number }>(steerPost(instance, id, message, text));
export const beginFile = (instance: string, id: string, name: string, size: number, signal: AbortSignal) => post<FileInfo>(filePost(instance, id, name, size), signal);
export const writeFile = (instance: string, file: string, offset: number, data: string, signal: AbortSignal) => post<FileInfo>(partPut(instance, file, offset, data), signal);
/** 応答は受付の時点の値で、結果は getCatalog で読む */
export const checkCatalog = (instance: string, provider: string, refresh: boolean) => post<Catalog>(catalogPost(instance, provider, refresh));
export const chooseNext = (instance: string, provider: string) => post<Supervisor>(nextPut(instance, provider));
export const renewPartner = (instance: string, partner: string) => post<Partner>(renewPost(instance, partner));
export const cancelRequest = (instance: string, request: string) => post<PermissionRequest>(cancelPost(instance, request));
export const archiveCall = (instance: string, id: string, archived: boolean) => post<Call>(archivePut(instance, id, archived));

/** 会話が頼んだ配信。compositor は合成するホスト。tab_id と window_id は、頼んだ会話の中だけの番号 */
/** history は履歴の状態。前の版のホストでは、history と history_seconds がない */
export type Stream = { name: string; compositor: string; status: string; reason: string | null; history_seconds?: number; history?: "off" | "waiting" | "recording" | "outdated"; windows: readonly { status: string; capture: { type: "chrome"; host: string; tab_id: number } | { type: "computer_use"; host: string; window_id: number } }[] };
export const getStreams = (instance: string) => items(get<{ items: Stream[] }>("/streaming", instance));
/** 配信の視聴。1 回目は offer なしで経路の設定（ice_servers）だけを受け取り、2 回目に offer を渡して answer を受け取る */
export const connectStream = (instance: string, name: string, offer: string | null, signal: AbortSignal) => post<{ ice_servers: RTCIceServer[]; answer: string | null }>(toPost("/streaming/connect", instance, offer === null ? { name } : { name, offer }), signal);

type Ticks = { busy: number; total: number; core_count: number };
type Amount = { used: number; total: number };
/** cpu は起動からの累計（単位は OS ごとに違う）、ほかはバイト */
export type HostMetrics = { cpu: Ticks; memory: Amount; storage: Amount & { free: number } };
/** window_seconds は枠の長さ */
export type Quota = Limit & { window_seconds: number | null };
/** AI ごとの控え。limits の null は未取得、fetched_at は limits を取得した時刻、failed は最後の取得の失敗 */
export type Quotas = { provider: string; limits: Quota[] | null; started_at: string | null; fetched_at: string | null; checking: boolean; failed: boolean };
export const getMetrics = (instance: string, signal: AbortSignal) => get<HostMetrics>("/host-metrics", instance, signal);
/** 控えを読むだけで、取得は始めない */
export const getLimits = (instance: string, signal: AbortSignal) => items(get<{ items: Quotas[] }>("/limits", instance, signal));
/** 取得を頼む。間隔と重複はランタイムが決める */
export const askLimits = (instance: string, provider: string, signal: AbortSignal) => post<Quotas>(toPost("/limits", instance, { provider }), signal);

/** PC 操作（Chrome と Computer Use）の接続・確認待ち・配信。revision は overview の pc_revision と同じ番号で、変わるたびに増える */
export type PcStatus = { revision: number; chrome: PcChrome; computer_use: PcComputerUse; asks: readonly PcAsk[] };
/** supported が偽なら、この OS では使えない。profiles は今動いている Chrome で、空は、動いていないかつながるのを待っている */
export type PcChrome = { supported: boolean; profiles: readonly PcProfile[] };
/** manageable が偽なら前の版の拡張で、id は null のことがある。detail は接続を試している理由。missing_grants は、許可してあるのに Chrome 自体の権限がないもの（default は未設定のサイト） */
export type PcProfile = { id: string | null; manageable: boolean; version: string; state: "connected" | "connecting" | "busy" | "off"; detail: string | null; missing_grants: readonly { kind: "site" | "default" | "history"; site?: string }[]; streams: readonly { tab_id: string; title: string; blackout?: PcBlackout | null; seen_at: string | null }[] };
/** タブの配信を黒画面・無音にしている理由。permission は読取の許可がない、declined はサイトが「拒否」 */
export type PcBlackout = "permission" | "declined";
/** manageable は操作プログラムが管理の要求に答えられるか。偽なら child_session は null */
export type PcComputerUse = { state: "unsupported" | "unassigned" | "unavailable" | "starting" | "failed" | "off" | "connected"; reason: string | null; manageable: boolean; child_session: PcChildSession | null; streams: { count: number; seen_at: string | null } };
/** Child Session。visible の null は、表示中か分からない */
export type PcChildSession = { state: "closed" | "signing" | "starting" | "open" | "waiting" | "failed" | "outdated" | "stuck"; visible: boolean | null; detail: string | null };
export type PcAnswer = "deny" | "read" | "operate" | "once";
/**
 * 操作先でユーザーの回答を待っている確認。host・conversation_id・name は依頼した会話（name は相手が決めた文なので、いつも文字として出す。content の中も同じ）、origin はアプリの発行元か場所、inside_sites は埋め込み枠の外側のサイト（外から順）。
 * 答えは choices にあるものだけ。answer が once なら許可した後、使われるのを待っていて、expires_at は期限。needs_grant は、許可したが Chrome 自体の権限がない。
 * revision は見せた内容の印で、回答に付けると、操作先が今の内容と照合する。request_ids は依頼した会話のホストの PermissionRequest の id（空なら、答えを会話に自動で届けられない）
 */
export type PcAsk = { id: string; revision: string; feature: Permission["feature"]; profile_id: string | null; request_ids: readonly string[]; host: string; conversation_id: string; name: string; needs: Permission["needs"]; target_name: string; origin: string | null; inside_sites: readonly string[]; choices: readonly PcAnswer[]; answer: "once" | null; expires_at: string | null; needs_grant: boolean; content: PcContent | null };
/** 確認の中身。final は元に戻せないことがある操作、omitted_count は省いた項目の数 */
export type PcContent = { action: string; final: boolean; title: string; text: string; fields: readonly { name: string; value: string }[]; omitted_count: number; files?: readonly { name: string; size: number }[] };
export type PcLevel = "deny" | "read" | "operate";
export type PcDefault = "ask" | "read" | "operate";
export type PcLookup = "tab_list" | "history" | "app_list" | "installed_apps";
export type PcChoice = "deny" | "ask" | "always";
/** 一覧か未割当の取得の扱い。granted は、要る Chrome 自体の権限があるか */
export type PcConsent = { choice: PcChoice; granted: boolean };
/** サイト（site）かアプリ（app_id・name・origin）1 つの許可 */
export type PcPermit = { level: PcLevel; site?: string; granted?: boolean; app_id?: string; name?: string; origin?: string };
/** サイトかアプリのアイコン（data: の URL） */
export type PcIcon = Pick<PcPermit, "site" | "app_id"> & { icon: string };
/** Chrome か Computer Use の権限の全部。default_granted と granted は Chrome だけで、要る Chrome 自体の権限があるか。hosts は Computer Use だけで、許可が及ぶ別のホスト */
export type PcPermits = { default_level: PcDefault; default_granted?: boolean; items: readonly PcPermit[]; lookup: Readonly<Partial<Record<PcLookup, PcConsent>>>; attach: PcConsent; hosts?: readonly string[] };
/** タブとウインドウを渡せる会話。id はホスト名付き（laptop:C8） */
export type PcReceiver = { id: string; host: string; conversation_id: string; name: string };
/** holder は担当の会話（ユーザーのものは null） */
export type PcTab = { id: string; title: string; url: string; window_id: number; index: number; active: boolean; pinned: boolean; audible: boolean; holder: PcReceiver | null; icon?: string | null };
/** permission が closed のものは渡せない */
export type PcApp = { id: string; app_id: string; name: string; origin: string; title: string; child_session: boolean; permission: string; hidden: string | boolean | null; holder: PcReceiver | null; icon?: string | null };
/** 渡す先がユーザー */
export const PC_USER = "user";

const pcPost = <T>(instance: string, path: string, body: object = {}) => post<T>(toPost(`/pc/${path}`, instance, body));
const pcPut = <T>(instance: string, path: string, body: object) => post<T>(toPost(`/pc/${path}`, instance, body, "PUT"));
const ofProfile = (id: string) => `?profile_id=${encodeURIComponent(id)}`;
/** 書き込みは、どれも済んだ後の姿を返す */
export const getPcStatus = (instance: string) => get<PcStatus>("/pc/status", instance);
export const answerPcAsk = (instance: string, { id, revision }: Pick<PcAsk, "id" | "revision">, answer: PcAnswer) => pcPost<PcStatus>(instance, `asks/${encodeURIComponent(id)}/answer`, { revision, answer });
/** 画面の「接続」と「停止」（disconnect）。どの状態でも受け付ける */
export type PcLink = "connect" | "disconnect";
export const linkChrome = (instance: string, profile_id: string, to: PcLink) => pcPost<PcStatus>(instance, `chrome/${to}`, { profile_id });
export const linkComputerUse = (instance: string, to: PcLink) => pcPost<PcStatus>(instance, `computer-use/${to}`);
export const turnChildSession = (instance: string, to: "open" | "show" | "hide") => pcPost<PcStatus>(instance, `computer-use/child-session/${to}`);
/** Child Session を終える。今の状態が from になければ、操作先が何もせずに断る */
export const quitChildSession = (instance: string, from: readonly PcChildSession["state"][]) => pcPost<PcStatus>(instance, "computer-use/child-session/quit", { from });
export const stopTabStream = (instance: string, profile_id: string, tab_id: string) => pcPost<PcStatus>(instance, "chrome/streams/stop", { profile_id, tab_id });
export const stopAppStreams = (instance: string) => pcPost<PcStatus>(instance, "computer-use/streams/stop");
/** 前の版のホストは、権限の応答に attach がなく、アプリの一覧の経路も知らない */
const outdated = () => new SystemError("このホストの鷺沢システムの更新が必要です", 0);
/** 権限の読み書き。item はサイトかアプリ 1 つの経路と項目の名前、more はどの書き込みにも付ける項目 */
const permitsAt = (feature: "chrome" | "computer-use", item: "site" | "app", key: "site" | "app_id", more: object, query: string) => {
  const put = (instance: string, part: string, body: object) => pcPut<PcPermits>(instance, `${feature}/permissions/${part}`, { ...more, ...body });
  return {
    get: async (instance: string) => {
      const found = await get<Omit<PcPermits, "attach"> & { attach?: PcConsent }>(`/pc/${feature}/permissions${query}`, instance);
      if (!found.attach) throw outdated();
      return { ...found, attach: found.attach };
    },
    /** アイコンの分かるものだけ。許可より遅いことがあり、操作先が前の版なら読めない */
    getIcons: (instance: string) => items(get<{ items: PcIcon[] }>(`/pc/${feature}/permissions/icons${query}`, instance)),
    idOf: (x: Pick<PcPermit, "site" | "app_id">): string => x[key] ?? "",
    /** level の null は設定を消す */
    setItem: (instance: string, id: string, level: PcLevel | null) => put(instance, item, { [key]: id, level }),
    setDefault: (instance: string, level: PcDefault) => put(instance, "default", { level }),
    setLookup: (instance: string, name: PcLookup, choice: PcChoice) => put(instance, "lookup", { name, choice }),
    setAttach: (instance: string, choice: PcChoice) => put(instance, "attach", { choice }),
  };
};
export const chromePermits = (profile_id: string) => permitsAt("chrome", "site", "site", { profile_id }, ofProfile(profile_id));
export const appPermits = permitsAt("computer-use", "app", "app_id", {}, "");
/** アプリの許可が及ぶ別のホスト。前の版のホストでも読める */
export const getReach = async (instance: string) => (await get<Pick<PcPermits, "hosts">>("/pc/computer-use/permissions", instance)).hosts ?? [];
export const getTabs = (instance: string, profile_id: string) => items(get<{ items: PcTab[] }>(`/pc/chrome/tabs${ofProfile(profile_id)}`, instance));
/** to は PcReceiver の id か PC_USER */
export const assignTabs = (instance: string, profile_id: string, tab_ids: readonly string[], to: string) => items(pcPost<{ items: PcTab[] }>(instance, "chrome/tabs/assign", { profile_id, tab_ids, to }));
export const getApps = (instance: string) =>
  items(get<{ items: PcApp[] }>("/pc/computer-use/apps", instance)).catch((e: unknown) => {
    throw asError(e).status === 404 ? outdated() : e;
  });
export const assignApps = (instance: string, window_ids: readonly string[], to: string) => items(pcPost<{ items: PcApp[] }>(instance, "computer-use/apps/assign", { window_ids, to }));
/** unavailable_hosts は、今は会話を確かめられないホスト */
export const getReceivers = (instance: string, feature: Permission["feature"]) => get<{ items: PcReceiver[]; unavailable_hosts: string[] }>(`/pc/receivers?feature=${feature}`, instance);
