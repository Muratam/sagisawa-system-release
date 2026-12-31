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
 * resumable は再開に必要な記録があるか（終了した会話だけ真になる。AI の側の記録が消えていれば、真でも再開できない）、writable は稼働中で画面から操作できるか（ランタイムの中で起動した会話は偽）、updated_at は発言の受付・開始・終了のうち最新の時刻（発言が無ければ null）。link は会話の識別子（再起動の後も同じで、番号が別の会話に振り直されたら違う値になる。宛先を見分けるだけで、書き込みには instance が要る）、archived はチャットの一覧での印。title はチャットと統括の最初の発言の 1 行目（発言が無ければ null。ワーカーとレビュワーではいつも null）、ending は終わり方（failed は AI の接続が自分から終わった。稼働中か不明なら null）、activity は AI の接続の様子（asleep は応答を終えて休止中のチャットで、発言を送れば自動で復帰する。waking は復帰中、awake は動作中、終了した会話は null。休止中と復帰中も running と writable は真）。needs_user は本人の確認や操作を待っているチャットか（点灯も消灯もランタイムが決める）。
 * waiting は返答を待っている発言の番号、bad は最後に終わった返答が得られなかったか（failed は失敗、unknown は AI に渡した後の中断で結果が不明。ユーザーの中断は数えない）、left は終わった会話に残った、返答を得られなかったユーザーの発言（first は最初の 1 件）。
 * active_at は最後に出来事のあった時刻、revision は休止と復帰を除く最後の変化の番号（増えたら、履歴・添付・設定を読み直す）、started は最後の起動か再開の番号、settled は最後の設定の変更の結果（event はその番号）、task はワーカーとレビュワーの担当タスク。number はパートナーの会話なら個体の id
 */
export type Call = { id: string; number: string; role: string; provider: string; running: boolean; messages: number; resumable: boolean; model: string; effort: string; writable: boolean; updated_at: string | null; link: string; archived: boolean; title: string | null; ending: "finished" | "stopped" | "failed" | null; activity: "awake" | "asleep" | "waking" | null; needs_user?: boolean; waiting: readonly number[]; bad: "failed" | "unknown" | null; left: { count: number; first: Pick<Message, "id" | "status" | "reason" | "resets_at" | "received_at" | "started_at"> } | null; active_at: string | null; revision: number; started: number; settled: { event: number; ok: boolean } | null; task: { title: string; supervisor: string } | null };
/** AI ごとの能力。http は画面から起動・再開できるか、switch はモデルの変更が次の発言から（next）か再開時だけ（restart）か。steer は返答中の追加指示 */
export type Capability = { provider: string; http: boolean; login: boolean; tools: string[]; switch: "next" | "restart"; images: boolean; steer: boolean };
/** 選べるモデル。default は、画面に出す候補（Choices）では、選んでいたエフォートがそのモデルに無いときに選ぶ値 */
export type Model = { id: string; name: string; efforts: string[]; resolved: string; default: string };
/** モデルとエフォート。"" は、変更では今のまま、再開では前回のまま */
export type Choice = { model: string; effort: string };
/** 画面に出す候補と、開いたときに選ぶ値（会話が無ければ新しいチャットの既定、会話では今の値。分からなければ ""）。どのモデルとエフォートをどの順に出すかは、ランタイムが決める */
export type Choices = Choice & { models: Model[] };
/** 会話が無くても読める、AI ごとの最後に取得できたモデル（models と fetched_at の null は未取得）。checking は取得中、failed は最後の取得の失敗で、models は前の控え。choices は、未取得でも既定のモデルが入る */
export type Catalog = { provider: string; models: Model[] | null; choices: Choices; fetched_at: string | null; checking: boolean; failed: boolean };
/** used は 0〜1、resets_at は UNIX 秒 */
export type Limit = { name: string; used: number; resets_at: number | null };
/** model・effort は指定した値。current は AI から最後に届いた値で、届いていない項目は "" か null（終了した会話は全体が null）。models は、取得中か終了した会話なら null、取得できなければ空。choices は終了した会話でも入る */
export type Settings = Choice & { conversation: string; current: (Choice & { context_used: number | null; context_max: number | null; limits: Limit[] }) | null; models: Model[] | null; choices: Choices };
export type MessageStatus = "pending" | "completed" | "failed" | "unknown";
/**
 * 発言の種類と参照先。ランタイムが付けるもので、送り手は metadata を直接指定できない。画面では kind で種類を見分ける。
 * kind がないのはほかの会話からの発言で、needs_user は統括が本人に確認や操作を求めている印。未知の kind の通知は、題を付けず「通知」とだけ出す。
 * reply の failed と unrevived の reason では、返答が中断されたときは interrupted、返答を受け取れなかったときは lost が入る。
 * 会話の復帰に失敗したときは unrevived の reason に wake が入る。
 * job の label はコマンドの説明の写しで、表示にだけ使う。過去の履歴を変換した発言では、? の付いた項目が欠けることがある。
 */
export type Metadata =
  | { kind?: undefined; needs_user?: boolean }
  | { kind: "reply"; conversation: string; failed?: string }
  | { kind: "report"; task: string }
  | { kind: "result"; task: string; cancelled?: boolean }
  | { kind: "job"; job: number; returncode: number; label?: string }
  | { kind: "long_job"; job?: number; conversation?: string; minutes?: number }
  | { kind: "available"; task: string; action: "start" | "resume" }
  | { kind: "boot" }
  | ({ kind: "permission"; request: string; result: "allowed" | "denied" } & Permission)
  | { kind: "unrevived"; conversation?: string; reason?: string }
  | { kind: "brief" }
  | { kind: "handover"; stage: "prepare" | "ask" | "cancelled"; successor?: string }
  | { kind: "peer_request"; host: string; conversation: string }
  | { kind: "peer_reply"; host: string; conversation?: string; failed?: boolean };
/** Chrome か Computer Use で本人の許可が要る操作。host は操作先のホスト、target はサイトかアプリ、needs は必要な許可（act は重要操作の 1 回だけ、upload はファイルを渡す、stream はタブの配信）、action は act と upload の短い説明 */
export type Permission = { feature: "chrome" | "computer_use"; host: string; target: string; needs: "read" | "operate" | "act" | "upload" | "stream" | "tabs" | "history"; action: string | null };
/** 本人の回答を待っている許可の確認。conversation は依頼元の会話、at はできた時刻。許可と拒否は操作先だけで行い、ここからは取り消しだけができる */
export type PermissionRequest = Permission & { id: string; conversation: string; at: string };
/** AI が自分の返答に付ける印。needs_user は本人の確認や操作が必要なときに付ける */
export type ResponseMetadata = { needs_user?: boolean };
/**
 * status の unknown は、AI に渡した後に接続が切れて、処理したかどうか分からない。started_at は AI に渡した時刻（順番待ちなら null）。
 * reason は返答を得られなかった理由（interrupted は返答だけの中断で、この画面に中断の操作があった頃の記録にも残る、wake は休止からの復帰の失敗で、AI には渡っていない）、steps は経過の件数。
 * sender は、ほかの会話からの依頼なら送り元の会話。
 * resets_at は、利用枠の上限（limit）で失敗したときに AI が伝えた復旧時刻（UNIX 秒）。分からなければ null。
 * sender はほかの会話からの依頼の送り元、reply はその返答を送り元に戻したか（missed は届いていない、unneeded は戻さない返答。依頼でなければ null）。
 * added は、AI に渡すときに文（再開・復帰の知らせや、添付の名前と保存先）を添えたか。文は getAdded で読む。
 * extra は、経過に追加指示か遅れた返答があるか（履歴には出ないので、開いたら経過も読む）。
 * metadata と response_metadata は、それぞれ中身が空なら項目ごと省く。
 */
export type Message = { id: number; source: "user" | "system"; text: string; status: MessageStatus; answer: string | null; received_at: string; started_at: string | null; finished_at: string | null; reason: string | null; steps: number; resets_at: number | null; sender: string | null; added: boolean; extra: boolean; reply: { state: "waiting" | "returned" | "missed" | "unneeded" } | null; metadata?: Metadata; response_metadata?: ResponseMetadata };
/**
 * 経過の 1 件。text は途中の文、tool はツール（text は AI が書いた説明。コマンドの入力と出力は無い）、steer は返答中の追加指示、late は返答を閉じた後に届いた文。
 * state の unknown は終わりを見届けられなかったもの。job があれば、入力と出力をその番号で読める。detail は、届いたままの入出力の記録があるか（getDetail で読む）
 */
export type Step = { id: number; kind: "text" | "tool" | "steer" | "late"; state: "running" | "done" | "failed" | "unknown"; at: string; ended_at: string | null; text: string; tool: string; background: boolean; returncode: number | null; job: number | null; detail?: boolean };
/** 1 つの発言への返答の経過。draft は生成中か、返答になるか決まっていない最後の文、omitted は上限を超えて残さなかった件数、hidden はそのうち入出力の記録があるツールの件数（getHidden で並べる） */
export type Progress = { conversation: string; message: number | null; status: MessageStatus | null; draft: string; steps: Step[]; omitted: number; hidden?: number; response_metadata?: ResponseMetadata };
/** ツールの実行の記録の一部。data は JSON Lines（base64）で、文字の途中で切れることがある。open は続きが届き得るか、lost は保存できず記録にも載っていない件数 */
export type DetailPart = { data: string; next_offset: number; more: boolean; open: boolean; lost: number };
export type Hidden = { rows: { step: number; tool: string; at: string | null }[]; more: boolean };
/** instance はランタイムの起動ごとに変わる。会話・タスク・コマンドの番号はこれと組で扱う。restarting_at は再起動を予約した時刻、partners_failure はパートナーの設定の全体を読めない理由。partners の無い古いランタイムは、0 人とみなす。requests は回答を待っている許可の確認（古い順）で、無い古いランタイムは 0 件とみなす。user は連携していなければ null */
export type Status = { instance: string; restarting: boolean; restarting_at: string | null; supervisor: Supervisor; partners?: readonly Partner[]; partners_failure?: string | null; requests?: readonly PermissionRequest[]; user?: User | null };
/** 本人を表す GitHub のアカウント。icon は画像の版（無ければ null） */
export type User = { login: string; icon: string | null };
/** 設定にあるパートナー（設定順）。conversation は今の会話（まだ無ければ null）、starting は新しい会話を用意しているか、failure はつながらない理由（無ければ null）、icon は画像の版（無ければ null） */
export type Partner = { id: string; name: string; conversation: string | null; starting: boolean; failure: string | null; icon: string | null };
/** 実行中のコマンドと、どの会話にもまだ知らせていない結果不明のコマンド。conversation は起動元（ランタイムが実行したものは null） */
export type Job = { number: number; state: "running" | "unknown"; conversation: string | null; description: string; started_at: string | null };
/** 今の状態。whole なら全体で、違えば前に読んだ番号（event）の後に変わった会話とタスクだけ。jobs はいつも全部 */
export type Overview = Status & { event: number; whole: boolean; jobs: readonly Job[]; conversations: readonly Call[]; tasks: readonly Task[] };
/** 表の統括。handover は進行中の交代（preparing は後任の準備、noting は前任の引き継ぎを待つ間）、handover_failed は今の表の交代の失敗、start_failure は使える AI がなく最初の統括を起動できない理由と直し方（1 件につき 1 行）、next_provider は次の交代で新しく起動する統括の AI（表が無ければ null） */
export type Supervisor = { front: string | null; front_running: boolean; handover: { successor: string; stage: "preparing" | "noting" } | null; handover_failed: boolean; start_failure: string | null; next_provider: string | null };
/** 最終報告。supervisor は受け付けたときの担当（宛先）で、後で担当が替わっても変わらない。round は差し戻しを挟んだ何回目か（1 から） */
export type Report = { number: string; supervisor: string; text: string; round: number };
/**
 * 作業の条件と段階。places は登録プロジェクトと中のパス（空なら全体）、after は先にマージまで終わるのを待つタスク、question は判断・承認を待っている内容（待っていなければ ""）、question_target はその回答を待つ相手（user は本人、supervisor は担当の統括、null は不明）。
 * stage は waiting・working・reviewing・merging・delivering・done・cancelled。開始の操作をせずに進めたタスクは、進捗や報告があっても waiting のまま
 */
export type Work = { stage: string; question: string; question_target: string | null; places: { project: string; paths: string[] }[]; after: string[]; branch: string };
/**
 * progress.current は今の手順の番号（1 から total）。delivered は最終報告を宛先の統括に渡し終えたか、receiver は報告を読んだと記録した統括（無ければ ""）、reopened は差し戻して次の報告を待っているか、past は差し戻した前の報告（古い順）。
 * active_at は最後に出来事のあった時刻、wanted は開始か再開を断られて、できるようになるのを待っているか。取りやめも completed で、work.stage が cancelled になる。short は短い名前（付けていなければ null）
 */
export type Task = {
  number: string;
  request: string;
  short: string | null;
  supervisor: string;
  completed: boolean;
  work: Work;
  delivered: boolean;
  progress: { current: number; total: number; description: string } | null;
  report: Report | null;
  receiver: string;
  reopened: boolean;
  past: { report: Report; delivered: boolean; receiver: string }[];
  wanted: boolean;
  active_at: string | null;
};
/**
 * コマンドの詳細。failed は起動の失敗（コマンドは動いていない）で、動いたコマンドは終了コードが 0 でなくても finished。unknown はランタイムの異常終了で結果が分からない。
 * description は AI が付けた説明、command は入力の全文（記録が無ければ null）。conversation は起動元の会話（ランタイムが実行したものと、記録が無いものは null）。
 * finished_at は、failed では起動に失敗した時刻。時刻は古い記録では null のことがある。size は今までの出力のバイト数（ファイルが無ければ null）。
 * stopped_by の restart は、再起動の予約で止めたもの（state は finished、returncode は -9）
 */
export type JobState = "starting" | "running" | "finished" | "failed" | "unknown";
export type JobDetail = { number: number; returncode: number | null; state: JobState; description: string; command: string | null; conversation: string | null; started_at: string | null; finished_at: string | null; size: number | null; stopped_by: "restart" | null };
/** data は出力の一部（base64）。続きは next_offset から読む。文字の途中で切れることがある */
export type Output = { number: number; returncode: number | null; more: boolean; next_offset: number; data: string };
/** 会話のファイル。type はランタイムが中身から決めたもの。messages は添付した発言か、AI が渡したときに答えていた発言（どちらでもなければ空） */
export type FileInfo = { id: string; conversation: string; source: "user" | "ai"; name: string; size: number; type: string; received: number; ready: boolean; messages: number[] };
export type FilePart = { id: string; data: string; next_offset: number; more: boolean };
export type Receipt = { conversation: string; message: number };

/** 応答のコード。0 は応答が無い（通信の失敗・時間切れ） */
export class SystemError extends Error {
  readonly status: number;
  /** ログインが切れた（JSON でない応答） */
  readonly relogin: boolean;
  constructor(message: string, status: number, relogin = false) {
    super(message);
    this.status = status;
    this.relogin = relogin;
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
  const reason = (body as { error?: unknown } | null)?.error;
  if (!r.ok) throw new SystemError(typeof reason === "string" && reason ? reason : `失敗（${r.status}）`, r.status);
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
const at = (id: string) => `/conversations/${encodeURIComponent(id)}`;

/** 直接つないだ別のホスト。off は接続を止めている側（self は手元、peer は相手）。disconnected_at は最後に切れた時刻（接続中か、分からなければ null）、failure はつながっていない理由 */
export type Peer = { name: string; connected: boolean; off: "self" | "peer" | null; disconnected_at: string | null; failure: string | null };
/** name はこのホストの名前（通信の設定がなければ null） */
export type Peers = { name: string | null; peers: Peer[] };
export const getPeers = (signal: AbortSignal) => call<Peers>(`${API}peers`, { signal }, GET_MS);

/** machine は別の機械の名前（このサーバーなら ""）。応答の instance に機械の名前を付け、以後の要求の行き先にする */
const first = (machine: string): string => machine && `${machine}/`;
const named = <T extends { instance: string }>(machine: string, x: T): T => ({ ...x, instance: first(machine) + x.instance });
export const getStatus = async (machine: string): Promise<{ instance: string }> => named(machine, await get<{ instance: string }>("/status", first(machine)));
/** 前に読んだ所。これより後に変わった分を読む */
export type From = { instance: string; event: number };
/** from が無ければ全体を読む。from のランタイムが起動し直していれば 409 */
export const getOverview = async (machine: string, from: From | null): Promise<Overview> => named(machine, await getBulk<Overview>(`/overview${from ? `?after=${from.event}` : ""}`, from?.instance ?? first(machine)));
/** 中継が一度に受け付ける番号の数。超える分は全部の会話を読む */
const IDS_MAX = 200;
/** ids が無ければ全部。無い番号は応答に入らない */
export const getCalls = (instance: string, ids: readonly string[] = []) => getBulk<Call[]>(`/conversations${ids.length && ids.length <= IDS_MAX ? `?id=${ids.join()}` : ""}`, instance);
export const getMessages = (instance: string, id: string) => get<Message[]>(`${at(id)}/messages`, instance);
/** AI に渡したツールの定義。name と description のほかの項目（引数など）は AI ごとに違う */
export type Tool = { name: string; description: string };
/** AI に渡した指示文の全文・ツールの定義・ユーザーの発言の前に毎回付ける文。記録が無ければ null */
export type Given = { text: string | null; tools: Tool[] | null; mark: string | null };
export const getPrompt = (instance: string, id: string) => get<Given>(`${at(id)}/prompt`, instance);
/** owner はアイコンの持ち主の経路（partners/<id> か user）、data は画像（base64） */
export const getIcon = (instance: string, owner: string) => get<{ type: string; data: string }>(`/${owner}/icon`, instance);
/** 発言に添えて AI に渡した文。渡した順 */
export const getAdded = (instance: string, id: string, message: number) => get<{ texts: string[] }>(`${at(id)}/added?message=${message}`, instance);
export const getDetail = (instance: string, id: string, message: number, step: number, offset: number) => get<DetailPart>(`${at(id)}/detail?message=${message}&step=${step}&offset=${offset}`, instance);
/** 記録のうち、長いので分けて残した文字列 */
export const getBlob = (instance: string, id: string, blob: string, offset: number) => get<DetailPart>(`${at(id)}/detail?blob=${blob}&offset=${offset}`, instance);
export const getHidden = (instance: string, id: string, message: number, after: number) => get<Hidden>(`${at(id)}/details?message=${message}&after=${after}`, instance);
export const getCapabilities = (instance: string) => get<Capability[]>("/capabilities", instance);
/** 控えを読むだけで、取得は始めない */
export const getCatalog = (instance: string) => get<Catalog[]>("/models", instance);
export const getSettings = (instance: string, id: string) => get<Settings>(`${at(id)}/settings`, instance);
/** message はいつも指定し、読む間に次の発言へ移っても取り違えない */
export const getProgress = (instance: string, id: string, message: number, signal?: AbortSignal) => get<Progress>(`${at(id)}/progress?message=${message}`, instance, signal);
/** どの状態でも読める */
export const getJob = (instance: string, n: number) => get<JobDetail>(`/jobs/${n}`, instance);
export const getOutput = (instance: string, n: number, offset: number) => get<Output>(`/jobs/${n}/output?offset=${offset}`, instance);
export const getFiles = (instance: string, id: string) => get<FileInfo[]>(`${at(id)}/attachments`, instance);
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
export const messagePost = (instance: string, id: string, text: string, files: readonly string[] = []): Post => toPost(`${at(id)}/messages`, instance, files.length ? { text, files } : { text });
/** message は画面に出ている返答中の発言。返答がもう終わっていれば、ランタイムが何もせずに断る（次の返答には作用しない） */
export const steerPost = (instance: string, id: string, message: number, text: string): Post => toPost(`${at(id)}/steer`, instance, { message, text });
export const filePost = (instance: string, id: string, name: string, size: number): Post => toPost(`${at(id)}/attachments`, instance, { name, size });
/** data は offset からの中身（base64） */
export const partPut = (instance: string, file: string, offset: number, data: string): Post => toPost(`/attachments/${encodeURIComponent(file)}/data`, instance, { offset, data }, "PUT");
/** この AI のモデルの取得だけを始める。refresh が無ければ、控えが無いか 1 日以上前のときだけ取得する */
export const catalogPost = (instance: string, provider: string, refresh: boolean): Post => toPost("/models", instance, refresh ? { provider, refresh } : { provider });
/** 次の交代で新しく起動する統括の AI。動いている会話は変わらない */
export const nextPut = (instance: string, provider: string): Post => toPost("/supervisor/next", instance, { provider }, "PUT");
/** パートナーの新しい会話を始める。前の会話は履歴に残る。応答は受付だけで、替わったかは一覧の conversation で見る */
export const renewPost = (instance: string, partner: string): Post => toPost(`/partners/${encodeURIComponent(partner)}/conversation`, instance, {});
/** 許可の確認を待つのをやめる。許可の設定は変わらない */
export const cancelPost = (instance: string, request: string): Post => toPost(`/requests/${encodeURIComponent(request)}/cancel`, instance, {});
/** チャットの一覧での印だけを変える。終了も削除もしない */
export const archivePut = (instance: string, id: string, archived: boolean): Post => toPost(`${at(id)}/archive`, instance, { archived }, "PUT");

const post = <T>(p: Post, signal?: AbortSignal) => inTurn(p.to, () => call<T>(baseOf(p.to) + p.path, { ...p.init, signal }, POST_MS));
export const startCall = (instance: string, provider: Provider, pick: Choice) => post<Call>(startPost(instance, provider, pick));
export const resumeCall = (instance: string, id: string, pick: Choice) => post<Call>(resumePost(instance, id, pick));
/** 応答は受付の時点の値で、変わった後の値ではない。結果は会話の settled で届く */
export const changeSettings = (instance: string, id: string, pick: Choice) => post<Settings>(settingsPut(instance, id, pick));
export const sendMessage = (instance: string, id: string, text: string, files: readonly string[]) => post<Receipt>(messagePost(instance, id, text, files));
/** 応答は受付だけ。伝わったかは、経過で見る */
export const steerReply = (instance: string, id: string, message: number, text: string) => post<Receipt & { step: number }>(steerPost(instance, id, message, text));
export const beginFile = (instance: string, id: string, name: string, size: number, signal: AbortSignal) => post<FileInfo>(filePost(instance, id, name, size), signal);
export const writeFile = (instance: string, file: string, offset: number, data: string, signal: AbortSignal) => post<FileInfo>(partPut(instance, file, offset, data), signal);
/** 応答は受付の時点の値で、結果は getCatalog で読む */
export const checkCatalog = (instance: string, provider: string, refresh: boolean) => post<Catalog>(catalogPost(instance, provider, refresh));
export const chooseNext = (instance: string, provider: string) => post<Supervisor>(nextPut(instance, provider));
export const renewPartner = (instance: string, partner: string) => post<Partner>(renewPost(instance, partner));
export const cancelRequest = (instance: string, request: string) => post<PermissionRequest>(cancelPost(instance, request));
export const archiveCall = (instance: string, id: string, archived: boolean) => post<Call>(archivePut(instance, id, archived));

/** 配信の視聴。1 回目は offer なしで経路の設定（ice）だけを受け取り、2 回目に offer を渡して answer を受け取る */
export const connectStream = (instance: string, name: string, offer: string | null, signal: AbortSignal) => post<{ ice: RTCIceServer[]; answer: string | null }>(toPost("/streaming/connect", instance, offer === null ? { name } : { name, offer }), signal);

type Ticks = { busy: number; total: number; cores: number };
type Amount = { used: number; total: number };
/** cpu は起動からの累計（単位は OS ごとに違う）、ほかはバイト */
export type HostMetrics = { cpu: Ticks; memory: Amount; storage: Amount & { free: number } };
/** window_seconds は枠の長さ */
export type Quota = Limit & { window_seconds: number | null };
/** AI ごとの控え。limits の null は未取得、fetched_at は limits を取得した時刻、failed は最後の取得の失敗 */
export type Quotas = { provider: string; limits: Quota[] | null; started_at: string | null; fetched_at: string | null; checking: boolean; failed: boolean };
export const getMetrics = (instance: string, signal: AbortSignal) => get<HostMetrics>("/host-metrics", instance, signal);
/** 控えを読むだけで、取得は始めない */
export const getLimits = (instance: string, signal: AbortSignal) => get<Quotas[]>("/limits", instance, signal);
/** 取得を頼む。間隔と重複はランタイムが決める */
export const askLimits = (instance: string, provider: string, signal: AbortSignal) => post<Quotas>(toPost("/limits", instance, { provider }), signal);
