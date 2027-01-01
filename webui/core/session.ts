/**
 * 1 つのホストの会話の取得と操作（画面を持たない）。
 * ホストの数だけ使い、状態・識別子・書きかけ・添付・進行中の要求を、ホストの間で混ぜない。番号（C1 など）はホストごとに別なので、いつもこの単位の中で使う
 * - 取得: ランタイムの今の状態（/overview）は、同じホストのほかの画面と分け合う（feed.ts）。会話を開いているホスト（open）は短い間隔で読み、開いているものの中身は、その会話の changed_event_id が増えたときだけ読み直す
 * - 全体に入らない会話は、要るものだけを番号で読む（feed の fill）: リンク・書きかけの宛先・開いた会話に名前の出る相手・コマンドの起動元。全部を読むのは、履歴を開いている間だけ（wantPast）。どちらも、全体が届いたら読み直す
 * - 途中で失敗しても、読めた所までは残し、次はその続きから読む
 * - 一覧だけ: ほかのホストは、右の欄が見えている間（list）、欄に出す分だけを少し長い間隔で読む。開いているものの中身・経過・ファイルは読まず、何も開かない
 * - 見張り（watch）: ほかのタブを見ている間と画面が隠れている間は、異常と本人の対応待ちの印のために状態の差分だけを長い間隔で読む。開いているものの中身・経過・ファイル・コマンドは読まず、何も開かない
 * - ランタイムの識別子（instance）は起動のたびに変わり、控えを復元した後は同じ番号が別の会話を指すことがある。会話を読んだときの識別子をどの要求にも付け、
 *   替わっていればランタイムが操作の前に 409 で断る。古い操作を新しい識別子で送り直さない（読むだけの要求と、添付の転送だけは、同じ会話と確かめてからやり直す）
 * - 読み込みは 1 列に並べる（sync）。開いている会話の返答中の経過だけは、画面を見ている間、列とは別に短い間隔でも読む（STREAM_MS）。
 *   先に始めた要求の応答で、後のものを上書きしない（asks）。返答の終わりは表示せずに列で読み、途中の文と確定した返答を同時に入れ替える
 * - ランタイムの再起動が分かったら、知らせずにつなぎ直す（renew）。番号と link が両方とも同じ会話は、表示も書きかけも保つ。確かめられないものは閉じて表の統括を開き、その文は表の下書きに移す。
 *   宛先を確かめるのに要る会話まで読み終えてから、まとめて切り替える
 * - 自動では起動も再開も送信も送り直しもしない。何も選んでいなければ表の統括を開く（読むだけ）
 * - 表の統括を「表として」開いている間（onLead）に表が替わったら、読み直したときに新しい表を開き、書きかけの文を移す（openFront）。リンクから開いたものと、表でない会話は移さない
 * - モデルとエフォートの変更は、受け付けられても（202）まだ変わっていない。結果は会話の settled で見て、値は読み直したものだけを出す
 * - 追加指示は、画面に出ている返答中の発言の番号に結び付けて送り、その返答が終わっていればランタイムが断る。断られた追加指示を次の発言に変えて送ることもしない
 * - 新しい会話の画面で選んだ添付は、送信を押してチャットが起動するまで転送せずに持つ（hold）。起動したらその会話へ転送し、全部終わってから最初の発言を送る（begin）
 * - 添付は会話の id とランタイムの識別子に結び付けて送り、ほかの会話へは移さない。中身も名前もブラウザに保存しない。ランタイムが再起動しても、転送済みのものは残っていれば保ち、途中のものは初めから送り直す
 * - コマンドの詳細（入力の全文も入る）は、開いた行と画面が頼んだもの（wantJobs）だけ読む。入力は変わらないので、読み直すのは終わったときと、実行中の出力の末尾へ移るとき（readSize）だけ。出力は行を見ている間だけ読み、ここには残さない
 * - モデルの候補は、新しい会話の画面・モデルを変えて再開する欄・候補を読めなかった会話のモデルの面を開いている間だけ読む。取得を頼むのは、控えが無いか 1 日以上前のときと、取り直しを押したときだけ。中継が対応していなければ、動いている会話の設定から読む
 * - 会話の識別子（link）は、URL の会話が同じものかを見るだけに使う。再起動の後も同じ会話かを見るのにも使う。書き込みには、いつも今の instance を付ける
 * - 開いているものは onAt で知らせ、goTo で受け取る（URL）。書きかけと開いているものの番号は、ブラウザのタブ（sessionStorage）に、ランタイムと会話の識別子と組で残す
 */
import { createAttachments, type Attached } from "./attachments.ts";
import type { Feed } from "./feed.ts";
import type { Place } from "./place.ts";
import { SystemError, archiveCall, asError, cancelRequest, changeSettings, checkCatalog, chooseNext, getAdded, getBlob, getCapabilities, getCatalog, getDetail, getFiles, getHidden, getIcon, getJob, getMessages, getOutput, getProgress, getPrompt, getSettings, getStatus, refused, renewPartner, resumeCall, sendMessage, startCall, steerReply, type Call, type Capability, type Catalog, type Choice, type FileInfo, type Message, type Provider, type Status, type Task } from "./api.ts";
import { type Later, FIRST_PICK, STARTABLE, usablePick, sendWay, addDraft, arrived, carryDraft, type Change, type Changes, changing, type Details, FIRST, gaveUp, type Heads, isCallId, isPartner, type Jobs, type Links, linksOf, mergeCalls, mergeMessages, mergeProgress, NEW, nextLead, peopleOf, placeFound, placeOf, type Progresses, readSaved, relink, replying, samePlace, savedOf, type Sending, settleChanges, type Spot, staleCatalog, staleJobs, steered, strayTo, takeBack, toRead, type Tries, withError, without } from "./model.ts";
import { checkSize, downloadFile, uploadFile } from "./files.ts";

const WAIT_MS = 1000;
const IDLE_MS = 3000;
/** 返答中の経過だけを読む間隔（要求の始まりから）と、応答が遅いときに空ける最短の間 */
const STREAM_MS = 250;
const STREAM_GAP_MS = 50;
const DOWN_MS = 5000;
/** 画面に戻ったときなどに、読み直さずに使ってよい新しさ。同時に戻ったほかの画面と、1 回の要求で済ませる */
const JUST_MS = 300;
/** 別のホストの会話を開いていて、一覧だけを出している間隔 */
const LIST_MS = 5000;
/** 見張りの間隔。ほかのタブを見ている間と、画面が隠れている間（ブラウザは隠れたページのタイマーを 1 分に 1 回まで絞るので、それより短くしない） */
const WATCH_MS = 15_000;
const HIDDEN_MS = 60_000;
/** 切れてから、画面で知らせるまで。別のホストでは、切れたことがはっきり分かるので早く知らせる */
const CUT_MS = 30_000;
const AWAY_CUT_MS = 8000;
/** 切れてから、短い間隔でつなぎ直す間 */
const SOON_MS = 5000;
/** 開いたときに経過も読む、追加指示か遅れた返答のある発言の数（新しい順）。前のものは、押して開いたときに読む */
const MARKED = 10;

/** 番号の無い画面（URL には出さない）: 新しい会話・確認が要るもの（TURNS）・システムの異常・未処理（NOTICES）・PC 操作の設定（pcSettingsId） */
export { FIRST, NEW };
export const TURNS = "turns";
export const NOTICES = "notices";
/** PC 操作の対象: Chrome と Computer Use（裏の画面を含む） */
export type PcFeature = "chrome" | "apps";
/** PC 操作の設定の画面。操作先のホスト（このホストなら ""）と対象、Chrome ならプロファイル（番号が分からなければ ""）を含む */
export const pcSettingsId = (machine: string, feature: PcFeature, profile = "") => `pc:${machine}/${feature}/${profile}`;
/** PC 操作の設定の画面なら、その操作先と対象 */
export function pcSettingsOf(id: string | null): { machine: string; feature: PcFeature; profile: string } | null {
  const [, machine, feature, profile] = /^pc:([^/]*)\/(chrome|apps)\/(.*)$/.exec(id ?? "") ?? [];
  return machine === undefined ? null : { machine, feature: feature as PcFeature, profile };
}
/** 会話を開いていないホストの分も出す画面か */
export const isBoard = (id: string | null): boolean => id === TURNS || id === NOTICES || !!pcSettingsOf(id);
/** チャットのアーカイブと解除の、操作の対象としての名前（会話の再開と分ける） */
export const archiveId = (id: string) => `archive:${id}`;
/** 許可の確認の取り消しの、操作の対象としての名前 */
export const requestId = (id: string) => `request:${id}`;
/** パートナーの新しい会話の、操作の対象としての名前 */
export const partnerId = (id: string) => `partner:${id}`;
/** モデルの候補の取り直しと、次の統括の AI の、操作の対象としての名前 */
export const catalogId = (provider: string) => `models:${provider}`;
export const NEXT = "next";
/** どこまで読むか（冒頭の説明）。上から順に少ない */
export type Level = "watch" | "list" | "open";
/** 新しいチャットの書きかけ */
export type NewDraft = { text: string; files: readonly File[]; provider: Provider };
/** 一覧の詳細を一度に読む数 */
const BATCH = 6;

const SAVED = "sagisawa-system-drafts";

export type SystemState = {
  /** 一度も読めていなければ null */
  status: Status | null;
  /** 今の状態に入る会話と、要るので読んだ会話 */
  calls: readonly Call[];
  /** 未完了のタスクと、その依存先など */
  tasks: readonly Task[];
  /** calls に、終わったものも含めて全部の会話があるか */
  past: boolean;
  jobs: Jobs;
  /** 読んだコマンドの詳細。ブラウザには保存しない */
  details: Details;
  /** 最後の読み込みの失敗（読めていれば null） */
  error: SystemError | null;
  /** 切れたまま長いか（CUT_MS）。画面を見ていない間と、戻って読み直すまでは偽 */
  cut: boolean;
  /** 見る役で断られた（403）。本人として全部読み直せるまで、どの内容も書きかけも出さない */
  hidden: boolean;
  /** 開いているもの（会話の id か、番号の無い画面） */
  picked: string | null;
  /** 最後に表として開いた統括。ほかのものを開いている間も残し、次に表を開くときの書きかけの移し元にする */
  lead: string | null;
  /** 今開いているものが、表として開いた統括か（URL は /portal/system のまま）。表が替わったら付いていく */
  onLead: boolean;
  /** URL の番号が今のランタイムに無い（その番号） */
  gone: string | null;
  /** 新しい会話の画面で選んでいる AI */
  provider: Provider;
  /** 開いている会話の履歴（まだ読めていなければ null） */
  messages: readonly Message[] | null;
  /** 開いている会話の、読んだ経過 */
  progress: Progresses;
  /** 「次の発言として送る」を選んだときの、返答中だった発言 */
  later: Later;
  /** 開いている会話のファイル（まだ読めていなければ null） */
  files: readonly FileInfo[] | null;
  /** AI ごとの能力（まだ読めていなければ null） */
  capabilities: readonly Capability[] | null;
  /** 動いている統括とパートナーと、モデルの面か再開の設定を開いた会話の、設定と使用量 */
  heads: Heads;
  /** AI ごとの、新しいチャットで選べるモデルと、その取得の様子（まだ読んでいなければ null） */
  catalog: readonly Catalog[] | null;
  /** 「システムの異常・未処理」から開いた発言（開いている会話のもの） */
  spot: Spot | null;
  /** コマンドの詳細を、続けて読めなかった回数 */
  tries: Tries;
  /** この画面から頼んだ設定の変更（会話ごとの最後の 1 件） */
  changes: Changes;
  /** この画面から再開した会話と、そのときの発言の数。発言の前に終わったかを見る */
  resumed: Readonly<Record<string, number>>;
  /** 書きかけと送信中の文（会話の id か NEW・FIRST ごと） */
  drafts: Readonly<Record<string, string>>;
  sending: Readonly<Record<string, Sending>>;
  /** 操作の失敗（対象ごと。起動は NEW） */
  failed: Readonly<Record<string, string>>;
  /** 結果を待っている操作の対象（起動は NEW） */
  acting: string | null;
  /** 会話の識別子。ランタイムが再起動しても同じ会話かを見る。403 で隠している間も残す */
  links: Links;
  /** 使えなくなって外した添付の名前（会話ごと）。選び直すか、発言を送るまで出す */
  missing: Readonly<Record<string, readonly string[]>>;
};

const EMPTY: SystemState = {
  status: null,
  calls: [],
  tasks: [],
  past: false,
  jobs: {},
  details: {},
  error: null,
  cut: false,
  hidden: false,
  picked: null,
  lead: null,
  onLead: false,
  gone: null,
  provider: FIRST_PICK,
  messages: null,
  progress: {},
  later: {},
  files: null,
  capabilities: null,
  heads: {},
  catalog: null,
  spot: null,
  tries: {},
  changes: {},
  resumed: {},
  drafts: {},
  sending: {},
  failed: {},
  acting: null,
  links: {},
  missing: {},
};

/**
 * ランタイムが再起動した後の状態。宛先と開いているものは relink で決め、同じ会話のものと、宛先の無い入力だけを残す。
 * 頼んだ操作の結果はもう届かないので、待つのをやめる
 */
function renew(s: SystemState, calls: readonly Call[], fallback: string | null | undefined): SystemState {
  const next = relink(s, calls, fallback);
  const kept = (id: string | null) => !!id && !!s.links[id] && s.links[id] === next.links[id];
  // 会話の記録が残っていれば、会話に属さないコマンドの番号も同じ
  const stored = Object.keys(s.links).some(kept);
  const only = <T,>(r: Readonly<Record<string, T>>) => Object.fromEntries(Object.entries(r).filter(([id]) => kept(id)));
  const call = isCallId(next.picked);
  return {
    ...EMPTY,
    ...(({ drafts, sending, later, lead, links, picked, onLead }) => ({ drafts, sending, later, lead, links, picked, onLead }))(next),
    error: s.error,
    cut: s.cut,
    hidden: s.hidden,
    gone: s.gone,
    provider: s.provider,
    ...(call ? { messages: s.messages, progress: s.progress, files: s.files, spot: s.spot } : {}),
    missing: only(s.missing),
    // 開いている行の中身を消さない。実行中だったものは、この後で読み直す（staleJobs）
    details: Object.fromEntries(Object.entries(s.details).filter(([, x]) => (x.conversation_id ? kept(x.conversation_id) : stored))),
  };
}
/** 短い知らせの種類。文を出さないパートナー（createPartner）は、これで見分ける。refused と steer-refused は断られた発言と追加指示、renewed はつなぎ直したので届けなかったもの */
export type ToastKind = "refused" | "steer-refused" | "renewed" | "too-many-files" | "files-lost" | "other";
/** ランタイムが替わっていて断られた操作の理由 */
const RENEWED = "つなぎ直したので、もう一度行う";

/**
 * partner はパートナーの個体の id で、あればその今の会話だけを開き続ける。会話が新しくなれば付いていき、書きかけは鷺沢システムの画面と別に残す。
 * onAt は、開いているものの場所が替わった知らせ。replace は、開いていた会話が無くなって移ったか（戻っても開けないので、履歴に積まない）
 */
export function createSession(feed: Feed, { partner = "", onAt = () => {} }: { partner?: string; onAt?: (at: Place | null, replace: boolean) => void } = {}) {
  const { machine } = feed;
  const savedKey = `${SAVED}${machine && `@${machine}`}${partner && `:${partner}`}`;
  const cutMs = machine ? AWAY_CUT_MS : CUT_MS;
  // 通信の途中でも今の値を読めるように、書き換えは update だけで行う
  let now: SystemState = EMPTY;
  // 今の番号が指すランタイムの識別子（まだ読めていなければ null）
  let instance: string | null = null;
  // 履歴を読んだ会話と、設定を読んだ会話の、読んだときの revision
  let shown = "";
  const headAt = new Map<string, number>();
  // 全部の会話を要る所
  const pastBy = new Set<string>();
  // この画面で開いた会話。全体を読み直しても、戻れるように残す
  const visited = new Set<string>();
  // 起動できて、一覧に出たら開く会話。from は起動した画面で、そこから移っていたら開かない
  let opening: { from: string | null; id: string } | null = null;
  // 開いているものの URL での場所（表の統括と、番号の無い画面は null）と、URL から来て、まだ開いていない場所
  let placed: Place | null = null;
  let wanted: Place | null = null;
  let restored = false;
  let queue: Promise<unknown> = Promise.resolve();
  // 403 で隠した回数。隠す前に始めた読み込みの結果で、表示を戻さない
  let hides = 0;
  // 開いている会話で、経過を開いた発言
  let opened = new Set<number>();
  // 経過の要求の通し番号と、表示している返答中の経過を読んだ要求の番号
  let asks = 0;
  let drawn = 0;
  let asking = false;
  // モデルの面を開いた会話
  let sheet: string | null = null;
  // 再開のモデルとエフォートを選んでいる会話
  let tuning: string | null = null;
  // モデルの取得を頼んだ AI（画面を開くたびに 1 回まで）
  let checked = new Set<string>();
  // 詳細を頼まれたコマンド（頼んだ所ごと）と、その詳細を読んでいる途中か
  const wantedJobs = new Map<string, readonly number[]>();
  let loading = false;
  let level: Level | null = null;
  // ランタイムが再起動した後、転送済みの添付が残っているかをまだ確かめていない
  let unchecked = false;
  // 次に読めるのを待っている、添付の転送
  const waiters = new Set<() => void>();
  let lastSaved = "";
  let disposed = false;
  /** 欄に出す分まで読むか（画面が見えている）。偽なら見張りだけ */
  const looking = () => level !== null && level !== "watch" && !document.hidden;

  /** モデルを選ぶ画面を開いている AI（開いていなければ undefined） */
  const choosing = (s: Pick<SystemState, "picked" | "provider" | "calls" | "heads">): Provider | undefined => {
    // 会話を開いていないホストに残った「新しいチャット」は、画面に出ていない
    if (s.picked === NEW && level === "open") return s.provider;
    const of = (id: string | null, running: boolean) => STARTABLE.find((p) => s.calls.some((c) => c.id === id && c.running === running && c.provider === p));
    if (s.picked && s.picked === tuning) return of(s.picked, false);
    // 動いている会話の候補は設定から読む。取得できなかったとき（空）だけ
    return sheet && s.heads[sheet]?.models?.length === 0 ? of(sheet, true) : undefined;
  };

  /** 短い知らせ（6 秒で消える）。n は、同じ文を続けて出したときも出し直すための番号 */
  let toast: { text: string; n: number; kind: ToastKind } | null = null;
  let toastTimer: ReturnType<typeof setTimeout> | undefined;
  const tell = (text: string, kind: ToastKind = "other") => {
    toast = { text, n: (toast?.n ?? 0) + 1, kind };
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      toast = null;
      publish();
    }, 6000);
    publish();
  };
  const update = (f: (s: SystemState) => SystemState) => {
    const old = now;
    const s = f(old);
    if (s === old) return;
    now = s;
    publish();
    follow();
    // 操作の失敗は、どの画面でも同じ場所の短い知らせに出す
    for (const [id, text] of Object.entries(s.failed)) if (text && text !== old.failed[id]) tell(text, old.sending[id]?.steer === undefined ? "refused" : "steer-refused");
    // 前に残した値を読むまでは書かない。使い終えた後は、作り直したものの値を上書きしない
    if (!restored || instance === null || disposed) return;
    if ((["drafts", "sending", "later", "lead", "links", "picked", "onLead"] as const).every((k) => s[k] === old[k])) return;
    try {
      const saved = JSON.stringify(savedOf(s, instance));
      if (saved !== lastSaved) sessionStorage.setItem(savedKey, saved);
      lastSaved = saved;
    } catch {
      /* 保存できない設定のブラウザでは、読み込み直すと消える */
    }
  };

  /** 開いたものを URL に知らせる */
  const moved = (id: string | null, replace = false) => {
    const at = id && id !== now.status?.supervisor.front_id ? placeOf(id, now.calls) : null;
    if (samePlace(placed, at)) return;
    placed = at;
    onAt(at, replace);
  };

  // 最後につながった後、最初に失敗した時刻。error は失敗のたびに替わるので、別に持つ
  let cutAt: number | null = null;
  let cutTimer: ReturnType<typeof setTimeout> | undefined;
  // 画面を見ていない間の失敗。戻って始めた読み込みが失敗するまで、知らせない
  let away = true;
  const calm = () => {
    clearTimeout(cutTimer);
    away = true;
    if (now.cut) update((s) => ({ ...s, cut: false }));
  };
  /** 切れたまま cutMs を過ぎたら知らせる */
  const grade = () => {
    clearTimeout(cutTimer);
    if (cutAt === null || away || !looking() || now.cut) return;
    const due = cutAt + cutMs;
    const raise = () => update((s) => ({ ...s, cut: true }));
    // 画面に戻って読み直しても失敗したときは、もう過ぎている
    if (Date.now() >= due) return raise();
    // タイマーが大きく遅れたら PC のスリープの後なので、次の読み込みを待つ
    cutTimer = setTimeout(() => (Date.now() - due > 2000 ? calm() : raise()), due - Date.now());
  };

  /** 失敗を出す。403 なら、読み直しを待たずにその場で隠し、次は初めから読む */
  const fail = (error: SystemError) => {
    if (error.status === 403) {
      hides++;
      feed.forget();
    }
    update((s) => withError(s, error));
    cutAt ??= Date.now();
    grade();
  };

  /** 開くものを替える（読むのは次の読み込み）。表の統括を表として開くのは openFront */
  const show = (id: string | null, gone: string | null = null, onLead = false) => {
    if (isCallId(id)) visited.add(id);
    opened = new Set();
    tuning = null;
    checked = new Set();
    update((s) => ({ ...s, picked: id, lead: onLead ? id : s.lead, onLead, gone, messages: null, progress: {}, files: null, spot: null }));
  };

  /** 添付を、選んだときの会話に送る。途中でランタイムが再起動したら、途中までの分は残らないので、つなぎ直してから初めから送る（同じ会話でなければ read が外し、signal で止まる） */
  const toRuntime = async (file: File, signal: AbortSignal, progress: (p: { percent: number }) => void, to: string): Promise<string> => {
    for (;;) {
      const at = instance;
      if (!at) throw new Error("ランタイムにつながっていない");
      try {
        return await uploadFile(at, to, file, signal, (percent) => progress({ percent }));
      } catch (e) {
        const err = asError(e);
        if (signal.aborted) throw err;
        if (err.status === 403) {
          fail(err);
          void sync();
        }
        if (refused(err) && err.status !== 409) throw err;
        // 再起動で失敗したのかは、次につながったときに分かる
        while (instance === at) {
          const status = await getStatus(machine).catch(() => null);
          if (signal.aborted || status?.instance === at) throw err;
          if (instance !== at) break;
          await new Promise<void>((done) => {
            waiters.add(done);
            signal.addEventListener("abort", () => done(), { once: true });
          });
          if (signal.aborted) throw err;
        }
      }
    }
  };
  const { add, drop, items: attachedNow } = createAttachments((text) => tell(text, "too-many-files"), toRuntime, () => publish());
  // 新しい会話の画面で選んだ添付。宛先の会話がまだ無いので、大きさだけを見て持っておく
  const picks = new WeakMap<AbortSignal, File>();
  const hold = async (file: File, signal: AbortSignal): Promise<string> => {
    picks.set(signal, file);
    checkSize(file);
    return "held";
  };
  const { add: keep, drop: dropHeld, items: heldNow } = createAttachments((text) => tell(text, "too-many-files"), hold, () => publish());
  const attach = (files: readonly File[], to: string) => {
    if (to === NEW) return keep(files, to);
    update((s) => (s.missing[to] ? { ...s, missing: without(s.missing, to) } : s));
    add(files, to);
  };
  const detach = (k: number, to: string) => (to === NEW ? dropHeld : drop)((x) => x.k === k);

  /** 表の統括を表として開く。前に表として開いた統括から替わっていれば、書きかけの文を移す（送らない）。添付は前の会話に結び付いていて移せないので、外して名前を出す（送った文の添付は、文と一緒に前の会話に残す） */
  const openFront = (front: string) => {
    const from = now.lead;
    show(front, null, true);
    // 表がいない間に再起動して、宛先の無くなった文と、外した添付の名前
    update((s) => (s.drafts[FIRST] ? carryDraft(s, FIRST, front) : s));
    update((s) => (s.missing[FIRST] ? { ...s, missing: { ...without(s.missing, FIRST), [front]: [...(s.missing[front] ?? []), ...s.missing[FIRST]] } } : s));
    if (!from || from === front) return;
    update((s) => carryDraft(s, from, front));
    const files = now.sending[from]?.files;
    const left = attachedNow().filter((x) => x.to === from && !(x.id && files?.includes(x.id)));
    if (left.length) {
      drop((x) => left.some((y) => y.k === x.k));
      update((s) => ({ ...s, missing: { ...s.missing, [front]: [...(s.missing[front] ?? []), ...left.map((x) => x.name)] } }));
    }
  };

  /** パートナーの書きかけは、どれも今の会話のもの。交代の後に断られて前の会話に戻った文も、今の会話の入力欄に集める */
  const gather = () => {
    const to = now.picked;
    if (partner && isCallId(to)) update((s) => Object.keys(s.drafts).filter((id) => id !== to).reduce((x, from) => carryDraft(x, from, to), s));
  };

  /** 使えなくなった添付を外し、名前を to の入力欄に出す */
  const dismiss = (xs: readonly Attached[], to: string) => {
    if (!xs.length) return;
    drop((x) => xs.some((y) => y.k === x.k));
    update((s) => ({ ...s, missing: { ...s.missing, [to]: [...(s.missing[to] ?? []), ...xs.map((x) => x.name)] } }));
  };

  /** 一覧（会話・タスク・コマンドと統括の様子）を読んで入れ替える。再起動していれば、つなぎ直す。alive は、読む間に 403 で隠していないか。読む間に全体が入れ替わったら null で、読み直す */
  const readList = async (alive: () => boolean, age: number): Promise<string | null> => {
    const { epoch, status } = await feed.pull(age);
    const inst = status.instance;
    let json: string | null = null;
    try {
      if (!restored) json = sessionStorage.getItem(savedKey);
    } catch {
      /* 読めなければ、残っていないのと同じ */
    }
    const saved = readSaved(json);
    // 読み込み直す前に開いていたものと、URL が同じか
    const again = !!saved?.at && samePlace(wanted, saved.at);
    const renewed = instance !== null ? instance !== inst : !!saved && saved.instance !== inst;
    const s = now;
    const texts = [s, ...(saved ? [saved] : [])].flatMap((x) => [x.lead, ...Object.keys({ ...x.drafts, ...x.sending, ...x.later })]);
    const origins = [...wantedJobs.values()].flat().map((n) => s.details[n]?.conversation_id);
    // 会話が新しくなったパートナー
    const swaps = (s.status?.partners ?? []).flatMap(({ id, conversation_id: from }) => {
      const to = status.partners.find((p) => p.id === id)?.conversation_id;
      return from && to && from !== to ? [{ from, to }] : [];
    });
    if (pastBy.size) await feed.all();
    else await feed.fill([s.picked, ...visited, wanted?.id, sheet, tuning, opening?.id, ...status.partners.map((p) => p.conversation_id), ...status.requests.map((x) => x.conversation_id), ...texts, ...Object.keys(s.missing), ...attachedNow().map((x) => x.to), ...origins]);
    const got = feed.now();
    if (!alive() || got?.epoch !== epoch) return null;
    const { calls, tasks, jobs, past } = got;
    const { links } = s;
    restored = true;
    instance = inst;
    // 宛先の無くなった文を移す会話
    const fallback = partner ? status.partners.find((p) => p.id === partner)?.conversation_id : status.supervisor.front_id;
    // 会話の識別子の付いた URL は再起動の後も使えるので、開くときに確かめる
    if (renewed && (again || (!saved && !wanted?.link))) wanted = null;
    update((old) => {
      let x = old;
      if (saved) {
        const { drafts, sending, later, lead, links, at } = saved;
        x = { ...x, drafts, sending, later, lead, links, ...(renewed && again && at ? { picked: at.id } : {}) };
      }
      if (renewed) x = renew(x, calls, fallback);
      for (const { from, to } of swaps) x = carryDraft(x, from, to);
      // 使える AI がなかったのが、使えるようになった。再起動を挟まないので、AI の能力はここで読み直させる
      if (x.status?.supervisor.start_failure && !got.status.supervisor.start_failure) x = { ...x, capabilities: null };
      return { ...x, status: got.status, calls, tasks, past, links: { ...x.links, ...linksOf(calls) }, jobs, changes: settleChanges(x.changes, calls), ...(x.hidden ? { hidden: false, error: null } : {}) };
    });
    for (const { from, to } of swaps) {
      dismiss(attachedNow().filter((x) => x.to === from), to);
      if (now.picked === from) opening = { from, id: to };
    }
    if (!renewed) return inst;
    const next = now;
    const kept = (id: string | null | undefined) => !!id && !!links[id] && links[id] === next.links[id];
    unchecked = true;
    shown = "";
    if (!kept(sheet)) sheet = null;
    if (!kept(tuning)) tuning = null;
    if (!kept(opening?.id)) opening = null;
    dismiss(attachedNow().filter((x) => !kept(x.to)), strayTo(next.calls, fallback));
    if (next.picked === null && !wanted && !next.gone) moved(null, true);
    return inst;
  };

  /** 読んだ一覧から、開くものを決める */
  const arrange = () => {
    const { calls, status } = now;
    if (partner) {
      const id = status?.partners.find((p) => p.id === partner)?.conversation_id ?? null;
      if (id !== now.picked) show(id);
      return gather();
    }
    const made = opening;
    if (made && calls.some((c) => c.id === made.id)) {
      opening = null;
      // 待つ間に別のものへ移っていたら、そのままにする
      if (now.picked === made.from) {
        show(made.id);
        moved(made.id);
      }
    }
    const at = wanted;
    if (at) {
      wanted = null;
      const found = placeFound(at, calls);
      if (now.picked === at.id && found) return update((s) => ({ ...s, onLead: false }));
      show(found ? at.id : null, found ? null : at.id);
    }
    const front = nextLead(now) ?? (now.picked === null && !now.gone ? status?.supervisor.front_id : null);
    if (front && calls.some((c) => c.id === front)) openFront(front);
  };

  /** 開いている会話の履歴・経過・添付を読む。読めなければ、次にまた初めから読む */
  const readTalk = async (inst: string, id: string, alive: () => boolean): Promise<void> => {
    const call = now.calls.find((c) => c.id === id);
    if (!call) return;
    const at = `${id}/${call.changed_event_id}`;
    let { messages, progress, files } = now;
    let askedAt = 0;
    const steer = now.sending[id]?.steer;
    const history = async (): Promise<readonly Message[]> => {
      const [list, kept] = await Promise.all([getMessages(inst, id), getFiles(inst, id)]);
      files = kept;
      messages = mergeMessages(messages ?? [], list);
      return messages;
    };
    const load = async (list: readonly Message[]) => {
      const marks = list.filter((m) => m.extra).map((m) => m.id);
      const numbers = toRead(list, progress, new Set([...marks.slice(-MARKED), ...opened, ...(steer === undefined ? [] : [steer])]));
      askedAt = ++asks;
      progress = mergeProgress(progress, numbers, await Promise.all(numbers.map((x) => getProgress(inst, id, x))));
    };
    const list = !messages || shown !== at ? await history() : messages;
    const [found] = await Promise.all([feed.fill(peopleOf(call, list)), load(list)]);
    const people = found.filter((c) => !now.calls.some((x) => x.id === c.id));
    // 履歴を読んだ後に返答が終わっていたら、途中の文だけが先に消えないように、履歴も読み直す
    const seen = progress;
    if (list.some((m) => seen[m.id] && seen[m.id]?.status !== m.status)) await load(await history());
    if (!alive()) return;
    shown = at;
    update((old) => {
      const s = { ...old, calls: mergeCalls(old.calls, people), links: { ...old.links, ...linksOf(people) } };
      // 読んでいる間に別のものへ移っていたら、開いていたものの中身は捨てる
      if (s.picked !== id) return s;
      // 読んでいる間に、短い間隔の読み込みがより新しい経過を表示していたら、それを残す
      const n = replying(messages, progress);
      if (n !== null && s.progress[n] && drawn > askedAt) progress = { ...progress, [n]: s.progress[n] };
      else drawn = askedAt;
      const sent = s.sending[id];
      const here = !!sent && sent.state !== "uploading" && sent.state !== "sending" && !!messages && (sent.steer === undefined ? arrived(messages, sent, files) : steered(progress, sent));
      return { ...s, messages, progress, files, sending: here ? without(s.sending, id) : s.sending };
    });
    // 発言に付いた添付は、入力欄に戻さない
    drop((x) => !!files?.some((f) => f.id === x.id && f.message_ids.length));
  };

  /** モデルの候補と、会話の設定と使用量を読む */
  const readModels = async (inst: string, alive: () => boolean): Promise<void> => {
    const s = now;
    let { catalog, heads } = s;
    const asked = choosing(s);
    if (asked) {
      const mine = () => catalog?.find((x) => x.provider === asked);
      const due = (x: Catalog | undefined) => !!x && staleCatalog(x, Date.now()) && !checked.has(asked);
      if (!catalog || mine()?.checking || due(mine())) {
        catalog = await getCatalog(inst);
        const old = mine();
        if (old && due(old)) {
          checked.add(asked);
          let next: Catalog;
          try {
            next = await checkCatalog(inst, asked, false);
          } catch (e) {
            const err = asError(e);
            if (err.status === 403 || err.status === 409) throw err;
            next = { ...old, failed: true };
          }
          catalog = catalog.map((x) => (x === old ? next : x));
        }
      }
    }
    // 使用量は返答の途中でも変わる。モデルの候補は、起動の直後は取得中（null）
    const read = new Map<string, number>();
    for (const c of s.calls) {
      if (c.running ? c.role !== "supervisor" && !isPartner(c) && c.id !== sheet : c.id !== tuning) continue;
      if (heads[c.id]?.models?.length && !c.waiting_message_ids.length && headAt.get(c.id) === c.changed_event_id) continue;
      try {
        heads = { ...heads, [c.id]: await getSettings(inst, c.id) };
        read.set(c.id, c.changed_event_id);
      } catch (e) {
        // 読めなければ前の値のままにし、次の読み込みでまた読む。ほかの表示は待たせない
        const err = asError(e);
        if (err.status === 403 || err.status === 409 || err.relogin) throw err;
      }
    }
    if (!alive()) return;
    for (const [id, revision] of read) headAt.set(id, revision);
    update((x) => ({ ...x, catalog, heads }));
  };

  /** 再起動の後、転送済みの添付が残っているかを確かめる */
  const checkFiles = async (inst: string): Promise<void> => {
    const held = attachedNow().filter((x) => x.id && !now.sending[x.to]?.files?.includes(x.id));
    for (const to of new Set(held.map((x) => x.to))) {
      const list = await getFiles(inst, to);
      dismiss(held.filter((x) => x.to === to && !list.some((f) => f.id === x.id && f.ready)), to);
    }
    unchecked = false;
  };

  const read = async (age: number): Promise<boolean> => {
    // 読む間にランタイムが再起動したか、403 で隠したら、全体から読み直す
    for (let turn = 0; turn < 4; turn++) {
      const turnHides = hides;
      const alive = () => hides === turnHides;
      const full = looking();
      try {
        const inst = await readList(alive, turn ? 0 : age);
        if (inst === null) continue;
        if (full) {
          // 別のホストの会話を見ている間は、表が替わっても何も開かず、次にこのホストを見たときに移る
          const open = level === "open";
          if (open) arrange();
          const { picked, capabilities } = now;
          const [able] = await Promise.all([capabilities ?? getCapabilities(inst), open && isCallId(picked) ? readTalk(inst, picked, alive) : null]);
          if (!alive()) continue;
          if (!capabilities) update((s) => ({ ...s, capabilities: able, provider: usablePick(s.provider, able) }));
          // パートナーだけの画面には、モデルも使用量も出さない
          if (!partner) await readModels(inst, alive);
          if (unchecked) await checkFiles(inst);
        }
      } catch (e) {
        if (asError(e).status !== 409) throw e;
        continue;
      }
      if (!alive()) continue;
      cutAt = null;
      clearTimeout(cutTimer);
      update((s) => ({ ...s, error: null, cut: false, hidden: false, tries: s.error ? {} : s.tries }));
      return true;
    }
    return false;
  };

  /** 前の読み込みの後に 1 回読む。読めたか（同じランタイムのままかは instance で見る） */
  const sync = (age = 0): Promise<boolean> => {
    const run = queue.then(async () => {
      if (looking()) away = false;
      try {
        const ok = await read(age);
        for (const done of ok ? waiters : []) {
          waiters.delete(done);
          done();
        }
        return ok;
      } catch (e) {
        fail(asError(e));
        return false;
      }
    });
    queue = run;
    return run;
  };

  /** 頼まれたコマンドの詳細を読む。表示を待たせないように、読み込みの列（sync）には入れない。読めなかった分は、次の読み込みの後にまた読む */
  const loadJobs = async () => {
    const inst = instance;
    if (loading || !inst || !looking()) return;
    const turnHides = hides;
    const alive = () => instance === inst && hides === turnHides;
    loading = true;
    try {
      const tried = new Set<number>();
      while (looking() && alive()) {
        const s = now;
        if (s.error) return;
        const wants = [...new Set([...wantedJobs.values()].flat())];
        const list = staleJobs(wants, s.jobs, s.details).filter((n) => !tried.has(n) && !gaveUp(s.tries, n)).slice(0, BATCH);
        if (!list.length) return;
        for (const n of list) tried.add(n);
        const got = await Promise.allSettled(list.map((n) => getJob(inst, n)));
        const denied = got.map((x) => (x.status === "rejected" ? asError(x.reason) : null)).find((e) => e?.status === 403);
        if (!alive()) return;
        if (denied) return fail(denied);
        const found = got.flatMap((x) => (x.status === "fulfilled" ? [x.value] : []));
        const missed = list.filter((_, i) => got[i].status === "rejected");
        // 起動元の名前を出すため。読めなければ番号で出し、次の読み込みでまた読む
        const origins = await feed.fill(found.map((d) => d.conversation_id)).catch(() => []);
        if (!alive()) return;
        update((x) => {
          const tries = Object.fromEntries(Object.entries(x.tries).filter(([n]) => !found.some((d) => d.id === Number(n))));
          for (const n of missed) tries[n] = (x.tries[n] ?? 0) + 1;
          return { ...x, tries, calls: origins.length ? mergeCalls(origins, x.calls) : x.calls, details: { ...x.details, ...Object.fromEntries(found.map((d) => [d.id, d])) } };
        });
      }
    } finally {
      loading = false;
    }
  };

  /** 全部の会話を読むように頼む。key は頼む所の名前で、on が偽なら外す */
  const wantPast = (key: string, on: boolean) => {
    if (!on) return void pastBy.delete(key);
    pastBy.add(key);
    if (!now.past) void sync();
  };

  /** 詳細の要るコマンドを頼む。まだ無いものを読む。key は頼む所の名前で、頼み直すと前の分と入れ替わる（空なら外す）。諦めたものも、頼み直せばまた読む */
  const wantJobs = (key: string, numbers: readonly number[]) => {
    if (!numbers.length) return void wantedJobs.delete(key);
    wantedJobs.set(key, numbers);
    if (numbers.some((n) => gaveUp(now.tries, n))) update((s) => ({ ...s, tries: Object.fromEntries(Object.entries(s.tries).filter(([n]) => !numbers.includes(Number(n)))) }));
    void loadJobs();
  };

  /** level の間隔で読み続ける。返す関数で止める */
  const watch = () => {
    let stop = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let busy = false;
    let again = false;
    const tick = async (age: number) => {
      clearTimeout(timer);
      if (stop) return;
      if (busy) {
        again = true;
        return;
      }
      busy = true;
      await sync(age);
      busy = false;
      if (stop) return;
      // 読んでいる間に画面に戻った・つながったら、間隔を待たずに読み直す
      if (again) {
        again = false;
        return void tick(JUST_MS);
      }
      void loadJobs();
      const s = now;
      const open = level === "open";
      // 一覧だけのときは、ここで頼んで結果を待っているものだけを急ぐ
      const wait = Object.values(s.changes).some(changing) || s.catalog?.some((x) => x.checking && x.provider === choosing(s)) || (open && (s.calls.some((c) => c.waiting_message_ids.length) || s.status?.restarting || s.status?.supervisor.handover)) || s.status?.partners.some((p) => p.starting);
      // 見る役（403）とログイン切れは、待っていても直らない
      const away = document.hidden || s.hidden || s.error?.relogin ? HIDDEN_MS : WATCH_MS;
      // 切れた直後は短い間隔で読み、短い再起動なら知らせを出す前につながるようにする
      const soon = open && cutAt !== null && Date.now() - cutAt < SOON_MS;
      const next = !looking() ? away : s.error ? (soon && !s.hidden && !s.error.relogin ? WAIT_MS : DOWN_MS) : wait ? WAIT_MS : open ? IDLE_MS : LIST_MS;
      // ほかの画面がこの間に読んでいれば、それで足りる
      timer = setTimeout(() => void tick(next * 0.9), next);
    };
    const wake = () => {
      if (!document.hidden) void tick(JUST_MS);
      else calm();
    };
    document.addEventListener("visibilitychange", wake);
    window.addEventListener("online", wake);
    void tick(JUST_MS);
    return () => {
      stop = true;
      clearTimeout(timer);
      calm();
      document.removeEventListener("visibilitychange", wake);
      window.removeEventListener("online", wake);
    };
  };

  // 返答中の発言の経過だけを、短い間隔で読む。前の応答が来てから次を読む。失敗の扱いは通常の読み込みに任せる
  const stream = (inst: string, id: string, answering: number) => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    let stop: AbortController | null = null;
    const next = async () => {
      const own = new AbortController();
      stop = own;
      const from = performance.now();
      const ask = ++asks;
      let wait = STREAM_MS;
      try {
        const got = await getProgress(inst, id, answering, own.signal);
        if (own.signal.aborted) return;
        const s = now;
        // 描き直す前に、別の会話へ移ったか、つなぎ直したか、返答が終わっていた
        if (instance !== inst || s.picked !== id || replying(s.messages, s.progress) !== answering) return;
        // 終わった経過だけを出すと、履歴を読むまで途中の文が消える
        if (got.status !== "pending") return void sync();
        if (ask > drawn) {
          drawn = ask;
          const progress = mergeProgress(s.progress, [answering], [got]);
          if (progress !== s.progress) update((x) => ({ ...x, progress }));
        }
      } catch {
        if (own.signal.aborted) return;
        wait = WAIT_MS;
      }
      timer = setTimeout(next, Math.max(STREAM_GAP_MS, wait - (performance.now() - from)));
    };
    const look = () => {
      clearTimeout(timer);
      stop?.abort();
      if (!document.hidden) void next();
    };
    document.addEventListener("visibilitychange", look);
    look();
    return () => {
      document.removeEventListener("visibilitychange", look);
      clearTimeout(timer);
      stop?.abort();
    };
  };
  // 追っている返答（無ければ ""）と、追うのをやめる関数
  let followed = "";
  let unfollow = () => {};
  /** 返答中の発言が替わったら、追う相手を替える */
  function follow(): void {
    const { status, picked: id, messages, progress, error } = now;
    const n = level === "open" && !error && isCallId(id) ? replying(messages, progress) : null;
    const key = n === null || !status ? "" : `${status.instance} ${id} ${n}`;
    if (key === followed) return;
    followed = key;
    unfollow();
    unfollow = key ? stream(status!.instance, id!, n!) : () => {};
  }
  let unwatch = () => {};
  /** どこまで読むか。null なら何も読まない（状態と書きかけは残る） */
  const setLevel = (next: Level | null) => {
    if (next === level) return;
    level = next;
    unwatch();
    unwatch = next ? watch() : () => {};
    follow();
  };
  /** もう使わない。転送も止める */
  const dispose = () => {
    disposed = true;
    setLevel(null);
    clearTimeout(toastTimer);
    drop(() => true);
    dropHeld(() => true);
    listeners.clear();
  };

  const pick = (id: string) => {
    wanted = null;
    // 起動を待っていた会話があっても、自分で選んだものを優先する
    opening = null;
    const s = now;
    const front = s.status?.supervisor.front_id === id;
    // リンクから開いていた表も、選び直したら表として開く
    if (s.picked === id && (!front || s.onLead)) return;
    if (front) openFront(id);
    else show(id);
    moved(id);
    void sync();
  };

  const showFront = () => {
    const s = now;
    const front = s.status?.supervisor.front_id;
    wanted = null;
    if (front && s.calls.some((c) => c.id === front)) openFront(front);
    else show(null);
  };
  /** 表の統括を開く（起動も送信もしない）。いなければ何も開かない */
  const home = () => {
    showFront();
    moved(null);
    void sync();
  };

  /** URL（戻る・進む・直接）で来た場所を開く。番号を確かめるのは read */
  const goTo = (at: Place | null) => {
    if (samePlace(placed, at)) return;
    placed = at;
    if (!at) return home();
    // タスクとコマンドの画面があった頃のリンク。URL を書き替えると、戻るを押すたびにここへ来るので、そのままにする
    if (/^[TJ]\d+$/.test(at.id)) showFront();
    else wanted = at;
    if (instance !== null) void sync();
  };

  /** 新しい会話の AI を選ぶ（起動はしない）。前の AI の起動の失敗は消す */
  const chooseProvider = (provider: Provider) => {
    if (now.provider === provider) return;
    update((s) => ({ ...s, provider, failed: without(s.failed, NEW) }));
    void sync();
  };

  const setDraft = (id: string, f: (old: string) => string) =>
    update((s) => {
      const text = f(s.drafts[id] ?? "");
      return { ...s, drafts: text ? { ...s.drafts, [id]: text } : without(s.drafts, id) };
    });

/**
 * 文を送る。files は添付の id で、断られたら入力欄に戻る。base は送る前の最後の番号で、届いたか分からないときに、履歴に出たかを見る。
 * steer は追加指示を伝える先の発言。away は、その会話を開いていなくても送る。
 * 添付の転送を待っていた文（uploading）があれば、下書きでなくその文を送る
 */
const deliver = async (id: string, base: number, what: string, run: (at: string, text: string) => Promise<unknown>, { files = [], steer, away = false }: { files?: readonly string[]; steer?: number; away?: boolean } = {}) => {
    const s = now;
    const held = s.sending[id]?.state === "uploading" ? s.sending[id] : null;
    const text = held ? held.text : (s.drafts[id] ?? "");
    const at = instance;
    if (!at || (!text.trim() && !files.length) || (s.sending[id] && !held) || (s.picked !== id && !away)) return;
    const sent = { text, base, ...(files.length ? { files } : {}), ...(steer === undefined ? {} : { steer }) };
    const link = s.links[id];
    const renewed = () => instance !== at;
    // 待つ間にランタイムが再起動して、同じ会話と確かめられなくなった。文は表の下書きに移っている（relink）
    const lost = () => renewed() && (!link || now.links[id] !== link);
    const settle = (state: Sending["state"]) => update((x) => (x.sending[id] ? { ...x, sending: { ...x.sending, [id]: { ...x.sending[id], state } } } : x));
    update((x) => ({ ...x, missing: without(x.missing, id), drafts: held ? x.drafts : without(x.drafts, id), sending: { ...x.sending, [id]: { ...sent, state: "sending" } }, failed: without(x.failed, id) }));
    try {
      await run(at, text);
      if (lost()) return;
      // 受け付けられたら、履歴か経過に出たときに消える（read）。すぐ読めなくても、出るまで残す。再起動していれば、記録に残ったかは分からない
      settle(renewed() ? "unknown" : "sent");
      await sync();
    } catch (e) {
      const err = asError(e);
      if (err.status === 403) fail(err);
      // 409 は、ランタイムが替わっていたのかを読み直して見分ける
      if (err.status === 409) await sync();
      if (lost()) return;
      if (refused(err) && renewed()) {
        update((x) => takeBack(x, id));
        tell(`${what}: ${RENEWED}`, "renewed");
        await sync();
      } else if (refused(err)) {
        update((x) => ({ ...takeBack(x, id), failed: { ...x.failed, [id]: `${what}: ${err.message}` } }));
        await sync();
      } else {
        // 届いているかもしれないので、下書きには戻さない（履歴に出れば消え、出なければ画面で戻せる）
        settle("unknown");
        await sync();
      }
    }
  };

  /** 書いた文を送る。返答中なら今の返答へ伝え、できなければ次の発言にする（sendWay）。どちらで送るかは押したときに決め、断られても送り方を変えて送り直さない */
  const send = async (id: string) => {
    const { messages, progress, later, capabilities, calls } = now;
    const items = attachedNow().filter((x) => x.to === id);
    const provider = calls.find((c) => c.id === id)?.provider;
    const able = capabilities ? !!capabilities.find((c) => c.provider === provider && c.http)?.steer : null;
    const way = sendWay(messages, progress, able, items.length > 0, later[id]);
    // 送り終えていない・失敗した添付を抜かして、文だけを送らない
    if (!messages || way.to === "wait" || items.some((x) => !x.id)) return;
    if (way.to === "steer")
      return deliver(id, progress[way.message]?.steps.at(-1)?.id ?? 0, "今の返答に伝えられなかった", (at, text) => steerReply(at, id, way.message, text), { steer: way.message });
    const files = items.flatMap((x) => x.id ?? []);
    await deliver(id, messages[messages.length - 1]?.id ?? 0, "送れなかった", (at, text) => sendMessage(at, id, text, files), { files });
  };

  /** 書いている文を、今の返答（message）へ伝えず次の発言として送るか */
  const setLater = (id: string, message: number | null) => update((s) => ({ ...s, later: message === null ? without(s.later, id) : { ...s.later, [id]: message } }));

  /** 終わった返答の経過を読む */
  const openSteps = (message: number) => {
    opened.add(message);
    // 見えた分をまとめて 1 回で読む
    if (asking) return;
    asking = true;
    setTimeout(() => {
      asking = false;
      void sync();
    }, 50);
  };

  /** 履歴の失敗した発言の文を、入力欄に入れる。未確認の送信はそのまま残す */
  const reuse = (id: string, text: string) => update((s) => addDraft(s, id, text));

  /** 届いたか分からない発言か、添付の転送を待っている発言を取り下げて、文と添付を入力欄に戻す（転送は続ける）。読み込み直した後は、添付は戻せない */
  const restore = (id: string) => {
    const sent = now.sending[id];
    if (sent?.state !== "unknown" && sent?.state !== "uploading") return;
    update((s) => takeBack(s, id));
    gather();
    if (sent.files?.some((f) => !attachedNow().some((x) => x.id === f))) tell("添付は戻せない。ファイルを選び直す。", "files-lost");
  };

  /** 押して結果を待つ操作。id は対象（起動は NEW）。断られたのか、できたか分からないのかを分けて出し、どちらでも読み直す */
  const operate = async (id: string, what: string, hint: string, run: (at: string) => Promise<unknown>) => {
    const at = instance;
    if (!at || now.acting) return;
    update((s) => ({ ...s, acting: id, failed: without(s.failed, id) }));
    try {
      await run(at);
      await sync();
    } catch (e) {
      const err = asError(e);
      if (err.status === 403) fail(err);
      if (err.status === 409) await sync();
      // 待つ間にランタイムが再起動していたら、番号が別のものかもしれないので、失敗を対象に結び付けない
      if (instance !== at) return tell(refused(err) ? `${what}できなかった: ${RENEWED}` : `${what}できたか分からない。${hint}`);
      const text = refused(err) ? `${what}できなかった: ${err.message}` : `${what}できたか分からない（${err.message}）。${hint}`;
      update((s) => ({ ...s, failed: { ...s.failed, [id]: text } }));
      await sync();
    }
    if (instance === at) update((s) => ({ ...s, acting: null }));
  };

  /** 新しいチャットを、最初の発言を送って始める。起動できたら文をその会話へ移してから送るので、発言に失敗しても、文は起動した会話の入力欄に残る（もう一度は起動しない）。添付があれば、起動した会話へ全部転送し終えてから送る。待つ間の文は送信中の発言として出し（uploading）、転送に失敗したら添付と一緒に入力欄へ戻す */
  const begin = async (provider: Provider, choice: Choice) => {
    const what = "起動したチャットに送れなかった";
    let made: { at: string; id: string } | null = null;
    const chosen = heldNow();
    if ((!now.drafts[NEW]?.trim() && !chosen.length) || chosen.some((x) => !x.id)) return;
    await operate(NEW, "起動", "一覧を確認してから起動し直す", async (at) => {
      const call = await startCall(at, provider, choice);
      // 起動の応答の前にランタイムが再起動していたら、番号は別の会話かもしれないので開かない。読めなければ、次に読めたときに開く（read）
      if (instance !== at) return;
      const files = heldNow().flatMap((x) => picks.get(x.controller.signal) ?? []);
      update((s) => {
        const text = s.drafts[NEW] ?? "";
        const drafts = without(s.drafts, NEW);
        return { ...s, links: { ...s.links, [call.id]: call.link }, ...(files.length ? { drafts, sending: { ...s.sending, [call.id]: { text, state: "uploading", base: 0 } } } : { drafts: { ...drafts, [call.id]: text } }) };
      });
      add(files, call.id);
      dropHeld(() => true);
      opening = { from: NEW, id: call.id };
      made = { at, id: call.id };
    });
    const to = made as { at: string; id: string } | null;
    if (!to) return;
    const { id } = to;
    const mine = () => attachedNow().filter((x) => x.to === id);
    const sent = mine();
    await Promise.all(sent.map((x) => x.up));
    // 待つ間に再起動していたら、文は下書きに戻っている（relink）
    if (instance !== to.at) return sent.length ? tell(`${what}: ${RENEWED}`) : undefined;
    // 待つ間に入力欄へ戻していたら送らない
    if (sent.length && now.sending[id]?.state !== "uploading") return;
    const files = mine().flatMap((x) => x.id ?? []);
    if (files.length !== sent.length) return update((s) => ({ ...takeBack(s, id), failed: { ...s.failed, [id]: `${what}: 添付を転送できなかった` } }));
    await deliver(id, 0, what, (at, text) => sendMessage(at, id, text, files), { files, away: true });
  };
  /** 新しいチャットの書きかけ（文・選んだ添付・AI）を取り出して空にする。接続先を選び直したときに、別のホストの新しいチャットへ渡す */
  const takeNew = (): NewDraft => {
    const { drafts, provider } = now;
    const files = heldNow().flatMap((x) => picks.get(x.controller.signal) ?? []);
    dropHeld(() => true);
    update((s) => ({ ...s, drafts: without(s.drafts, NEW), failed: without(s.failed, NEW) }));
    return { text: drafts[NEW] ?? "", files, provider };
  };
  /** 受け取った書きかけを、このホストの新しいチャットに足す。前からあった文は後ろに残す */
  const giveNew = ({ text, files, provider }: NewDraft) => {
    update((s) => ({ ...(text ? addDraft(s, NEW, text) : s), provider: usablePick(provider, s.capabilities) }));
    keep(files, NEW);
  };
  /** 終了した会話を同じ番号で続ける。書きかけは入力欄に戻るだけで、送らない */
  const resume = async (id: string, choice: Choice) => {
    await operate(
      id,
      "再開",
      "この会話が動いているかを確認する",
      async (at) => {
        const call = await resumeCall(at, id, choice);
        if (instance === at) update((s) => ({ ...s, resumed: { ...s.resumed, [id]: call.message_count }, changes: without(s.changes, id) }));
      },
    );
    // 過去の統括を再開して表にしたら、表として開き直す
    const s = now;
    if (s.picked === id && !s.onLead && s.status?.supervisor.front_id === id) home();
  };

  /** パートナーの新しい会話を始める。用意ができると、開いている画面と書きかけは新しい会話へ移る（readList）。前の会話は履歴に残る */
  const renewTalk = (partner: string) => operate(partnerId(partner), "新しい会話を開始", "一覧で確認する", (at) => renewPartner(at, partner));

  /** モデルの面を開いた会話の設定を読む（閉じたら null） */
  const peek = (id: string | null) => {
    sheet = id;
    checked = new Set();
    if (id) void sync();
  };

  /** 終了した会話の再開で選べるモデルを読む（開いている間だけ） */
  const tune = (id: string) => {
    tuning = id;
    void sync();
  };

  /** 稼働中の会話のモデルとエフォートを変える（"" は今のまま）。応答は受付だけで、結果は read が見る。発言は止めない */
  const change = async (id: string, choice: Choice) => {
    const at = instance;
    if (!at || now.acting || changing(now.changes[id])) return;
    const sent: Change = { ...choice, state: "sending", base: feed.now()?.event ?? 0 };
    // 応答より先に結果を読んでいたら、そのままにする
    const settle = (state: Change["state"]) => update((s) => (s.changes[id]?.state === "sending" ? { ...s, changes: { ...s.changes, [id]: { ...sent, state } } } : s));
    update((s) => ({ ...s, changes: { ...s.changes, [id]: sent }, failed: without(s.failed, id) }));
    try {
      await changeSettings(at, id, choice);
      if (instance !== at) return;
      settle("accepted");
      await sync();
    } catch (e) {
      const err = asError(e);
      if (err.status === 403) fail(err);
      if (err.status === 409) await sync();
      if (instance !== at) return tell(refused(err) ? `設定を変えられなかった: ${RENEWED}` : "設定を変えられたか分からない。今の設定を確認する");
      if (!refused(err)) {
        settle("unknown");
        await sync();
        return;
      }
      update((s) => ({ ...s, changes: without(s.changes, id), failed: { ...s.failed, [id]: `設定を変えられなかった: ${err.message}` } }));
      await sync();
    }
  };
  /** 「システムの異常・未処理」の発言を、その会話の中で開く */
  const openMessage = (spot: Spot) => {
    wanted = null;
    show(spot.conversation);
    update((s) => ({ ...s, spot }));
    moved(spot.conversation);
    void sync();
  };
  /** チャットの一覧での印だけを変える。終了も削除もしない */
  const archive = (id: string, archived: boolean) => operate(archiveId(id), archived ? "履歴へ移動" : "チャットへ移動", "一覧で確認する", (at) => archiveCall(at, id, archived));

  /** 許可の確認を待つのをやめる。許可の設定は変わらない */
  const cancel = (request: string) => operate(requestId(request), "取り消し", "一覧で確認する", (at) => cancelRequest(at, request));

  /** 次の交代で新しく起動する統括の AI を選ぶ。動いている会話は変わらない */
  const setNext = (provider: string) => operate(NEXT, "次の統括の AI を変更", "統括のアイコンから「次の統括」を確認する", (at) => chooseNext(at, provider));
  /** AI 1 つのモデルの候補を取り直す */
  const refetch = (provider: string) =>
    operate(catalogId(provider), "モデルの取得を開始", "候補を確認する", async (at) => {
      const got = await checkCatalog(at, provider, true);
      if (instance === at) update((s) => ({ ...s, catalog: s.catalog?.map((x) => (x.provider === provider ? got : x)) ?? null }));
    });

/** 開いているものの中身を読む。ランタイムが替わっていたら、つなぎ直して、同じものを開いたままのときだけ読み直す */
const reread = async <T,>(run: (at: string) => Promise<T>): Promise<T> => {
    const at = instance ?? "";
    const { picked } = now;
    try {
      return await run(at);
    } catch (e) {
      if (asError(e).status !== 409) throw e;
      await sync();
      if (instance === at || now.picked !== picked) throw e;
      return run(instance ?? "");
    }
  };

  /** コマンドの出力の続き。行を開いて見ている間だけ読み、ここには残さない（秘密が混ざり得る） */
  const readOutput = async (n: number, offset: number) => {
    try {
      return await reread((at) => getOutput(at, n, offset));
    } catch (e) {
      const err = asError(e);
      if (err.status === 403) fail(err);
      throw err;
    }
  };

  /** AI に渡した文と、ツールの入出力。行を開いたときだけ読み、ここには残さない */
  const readGiven = async <T,>(get: (at: string) => Promise<T>) => {
    try {
      return await reread(get);
    } catch (e) {
      const err = asError(e);
      if (err.status === 403) fail(err);
      throw err;
    }
  };
  const readIcon = (owner: string) => getIcon(instance ?? "", owner);
  const readPrompt = (id: string) => readGiven((at) => getPrompt(at, id));
  const readAdded = (id: string, message: number) => readGiven((at) => getAdded(at, id, message));
  const readDetail = (id: string, message: number, step: number, offset: number) => readGiven((at) => getDetail(at, id, message, step, offset));
  const readBlob = (id: string, blob: string, offset: number) => readGiven((at) => getBlob(at, id, blob, offset));
  const readHidden = (id: string, message: number, after: number) => readGiven((at) => getHidden(at, id, message, after));

  /** 実行中に増えた分も入った、今の出力の大きさ */
  const readSize = async (n: number) => {
    const job = await reread((at) => getJob(at, n));
    update((s) => ({ ...s, details: { ...s.details, [n]: job } }));
    return job.size;
  };

  /** 会話のファイルの中身。ここには残さない */
  const readFile = async (file: Pick<FileInfo, "id" | "size">, signal: AbortSignal, progress?: (percent: number) => void) => {
    try {
      return await reread((at) => downloadFile(at, file, signal, progress));
    } catch (e) {
      const err = asError(e);
      if (err.status === 403 && !signal.aborted) fail(err);
      throw err;
    }
  };

  const ops = { machine, tell, peek, sync: () => sync(), pick, home, goTo, chooseProvider, setDraft, send, setLater, begin, takeNew, giveNew, openSteps, reuse, restore, attach, detach, resume, tune, change, setNext, refetch, openMessage, archive, cancel, wantJobs, wantPast, readOutput, readIcon, renewTalk, readPrompt, readAdded, readDetail, readBlob, readHidden, readSize, readFile };
  const listeners = new Set<() => void>();
  const shot = () => ({ ...ops, state: now, toast, attached: [...attachedNow(), ...heldNow()] as readonly Attached[] });
  let view = shot();
  function publish(): void {
    view = shot();
    for (const run of [...listeners]) run();
  }
  const subscribe = (run: () => void): (() => void) => {
    listeners.add(run);
    return () => void listeners.delete(run);
  };
  return { view: () => view, subscribe, setLevel, dispose };
}
export type Session = ReturnType<typeof createSession>;
/** 1 つのホストの今の状態と操作。変わるたびに新しい値になり、操作の関数は替わらない。番号はホストごとに別なので、会話やタスクは、いつもこれと番号の組で渡す */
export type System = ReturnType<Session["view"]>;
