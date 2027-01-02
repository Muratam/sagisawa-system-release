/** PC 操作の画面の文と、ランタイムの語の読み替え */
import type { PcAnswer, PcAsk, PcBlackout, PcChildSession, PcComputerUse, PcLookup, PcProfile, PcReceiver } from "../core/api.ts";
import { hhmm } from "../core/format.ts";
import type { PcFeature } from "../core/place.ts";
import type { Tone } from "../shared/components/Status.tsx";
import type { IconName } from "../shared/icons/Icon.tsx";

/** 対象の見せ方。name は一覧と設定に出す名前 */
export const FEATURES: Readonly<Record<PcFeature, { icon: IconName; name: string }>> = {
  chrome: { icon: "globe", name: "Chrome" },
  apps: { icon: "monitor", name: "ComputerUse" },
};

/** 状態の見せ方。一覧にはランプだけを出し、設定には word と、対処が要るときの案内の note を出す */
export type Look = { tone: Tone; word: string; note?: string };

/** 表にない状態は、前の版のホストの緊急停止なので、停止中として見せる */
const lookOf = <State extends string>(looks: Readonly<Partial<Record<State, Look>> & { off: Look }>, state: State): Look => looks[state] ?? looks.off;

const CHROME_LOOKS: Readonly<Record<PcProfile["state"], Look>> = {
  connected: { tone: "ok", word: "接続中" },
  connecting: { tone: "run", word: "接続を試行中", note: "自動で再試行します。" },
  busy: { tone: "warn", word: "ほかの Chrome が接続中", note: "先に接続した Chrome を停止すると、こちらがつながります。" },
  off: { tone: "off", word: "停止中" },
};
/** 拡張を入れた Chrome が動いていない */
const NO_CHROME: Look = { tone: "off", word: "未接続", note: "拡張機能を入れた Chrome を起動し、接続をお待ちください。" };
/** Chrome 1 つの見せ方。x がなければ、動いている Chrome がない。つながっていても、対処が要るなら黄色にする */
export const chromeLook = (x?: PcProfile): Look => {
  if (!x) return NO_CHROME;
  const look = lookOf(CHROME_LOOKS, x.state);
  const need = !x.manageable ? "拡張機能が前の版" : x.missing_grants.length ? "Chrome の許可が必要" : "";
  return look.tone === "ok" && need ? { tone: "warn", word: `${look.word}（${need}）` } : look;
};
const COMPUTER_USE_LOOKS: Readonly<Record<PcComputerUse["state"], Look>> = {
  connected: { tone: "ok", word: "接続中" },
  off: { tone: "off", word: "停止中" },
  starting: { tone: "run", word: "起動中" },
  failed: { tone: "bad", word: "応答なし" },
  unavailable: { tone: "bad", word: "利用不可" },
  unsupported: { tone: "off", word: "" },
  unassigned: { tone: "off", word: "" },
};
export const computerUseLook = ({ state }: Pick<PcComputerUse, "state">): Look => lookOf(COMPUTER_USE_LOOKS, state);
/** signing の文の前には、ホストの名前を付ける */
export const CHILD_SESSION_LOOKS: Readonly<Record<PcChildSession["state"], Look>> = {
  closed: { tone: "off", word: "未起動" },
  signing: { tone: "warn", word: "サインイン待ち", note: " で Windows にサインインしてください。ロック中なら先に解除してください。5 分で中止します。" },
  starting: { tone: "run", word: "準備中" },
  open: { tone: "ok", word: "起動中" },
  waiting: { tone: "warn", word: "接続待ち", note: "「PC操作」の一覧で ComputerUse を接続すると、準備を続けます。" },
  failed: { tone: "bad", word: "準備に失敗", note: "「PC操作」の一覧で ComputerUse を停止してから接続し直してください。直らなければ、作業を保存して「終了」を押し、Child Session を開き直してください。" },
  outdated: { tone: "warn", word: "開き直しが必要", note: "Child Session が前の版のままです。中の作業を保存し、操作先のタスクトレイで Child Session のアイコン（重なった画面）を右クリックして「終える…」を選んでから、開き直してください。" },
  stuck: { tone: "bad", word: "入力を停止中", note: "マウスボタンかキーを離せません。Child Session を表示し、管理者の確認に答えるか、管理者権限のウインドウを閉じてください。直らなければ、作業を保存して「終了」を押し、Child Session を開き直してください。" },
};

/** 「配信中」のタブの状態 */
export const BLACKOUT_WORDS: Readonly<Record<PcBlackout, string>> = { permission: "読取未許可", declined: "サイト拒否" };
export const LIVE_WORD = "配信中";

/** 権限の状態の見せ方。color は、許可を選ぶ欄のアイコンの色 */
export type Grade = { name: string; icon: IconName; color?: string };
/** 許可の段階の名前・アイコン・色。Chrome と Computer Use の設定・確認・一覧で共通 */
export const GRADES = {
  deny: { name: "拒否", icon: "ban", color: "var(--bad)" },
  ask: { name: "確認", icon: "question", color: "var(--warn)" },
  read: { name: "読取", icon: "eye", color: "var(--accent)" },
  operate: { name: "操作", icon: "pencil", color: "var(--violet)" },
  allow: { name: "許可", icon: "check", color: "var(--ok)" },
} as const satisfies Readonly<Record<string, Grade>>;
/** 短い名前を補う説明。なぞったときと読み上げに出す */
const CHROME_OPERATE_HINT = "「操作」は読み取りも許可します";
const APP_OPERATE_HINT = "「操作」では読み取りに加え、保存・上書き・削除・送信・投稿・購入・予約も確認なしで実行できます。";
const APP_CONTROLS = "操作を取り消すには「権限」で「読取」か「拒否」に戻します。全アプリの操作を止めるには「停止」を押してください。";

/** 確認のボタン */
export const answerWord = (answer: PcAnswer, ask: Pick<PcAsk, "needs" | "answer">): string =>
  ({ deny: ask.answer ? "許可を取り消す" : GRADES.deny.name, read: ask.needs === "read" ? "読み取りを許可" : "読み取りだけ許可", operate: "操作も許可", once: "1 回だけ許可" })[answer];
/** 確認の画面で、何が起きるかを伝える文 */
export const askNote = (ask: Pick<PcAsk, "needs" | "feature" | "choices">): string => {
  const { needs, feature } = ask;
  const scope = LASTING + (feature === "computer_use" ? APP_PERMISSIONS : "別のホストの会話も対象です。");
  return {
    read: scope,
    operate: scope + denyNote(ask),
    act: "許可すると、依頼元の会話がこの操作を 10 分以内に 1 回だけ実行できます。",
    upload: "許可すると、依頼元の会話がこのファイルを 10 分以内に 1 回だけ渡せます。",
    tabs: "全タブ一覧には、あなたが開いたタブの題名と URL も含まれます。依頼元の会話が 10 分以内に 1 回だけ読めます。取得した内容は会話の記録に残ります。",
    history: "条件に合う閲覧履歴を渡します。依頼元の会話が 10 分以内に 1 回だけ読めます。取得した内容は会話の記録に残ります。",
    apps: "全アプリ一覧には、開いているウインドウと担当の会話が含まれます。題名は読み取りを許可したアプリだけに表示されます。依頼元の会話が 10 分以内に 1 回だけ読めます。取得した内容は会話の記録に残ります。",
    installed_apps: "条件に合うインストール済みアプリの一覧を渡します。依頼元の会話が 10 分以内に 1 回だけ読めます。取得した内容は会話の記録に残ります。",
    attach: `依頼元の会話が 10 分以内に 1 回だけ、この${feature === "chrome" ? "タブを担当し、会話のグループに移せます" : "ウインドウを担当できます"}。読み取りや操作には、別途${feature === "chrome" ? "サイト" : "アプリ"}の許可が必要です。`,
    stream: "Chrome で配信を始めるには、操作先で対象のタブを表示し、拡張機能「鷺沢システム」のアイコンを押してください。押すと配信が始まり、その PC ではタブの音が鳴らなくなります。",
  }[needs];
};
/** 1 回だけの許可が、まだ使われていないとき */
export const unusedWord = (until: string | null): string => `許可済み（未使用${until ? `・期限 ${hhmm(until)}` : ""}）`;
/** 回答が会話に届かない確認に添える */
export const UNTOLD = "回答は会話に届きません。続けるには、回答後に会話でお知らせください。";
/** 読み取りと操作の確認の近くに 1 度だけ出す短い注意 */
export const LASTING = "サイトやアプリの読み取り・操作への回答は「拒否」も含めて設定に残り、すべての会話に適用されます。";
/** 操作の依頼で「拒否」を押した結果。読み取りだけを残せるなら、その選び方も伝える。ほかの依頼では "" */
export const denyNote = ({ needs, choices }: Pick<PcAsk, "needs" | "choices">): string =>
  needs !== "operate" ? "" : choices.includes("read") ? "「拒否」を押すと読み取りもできなくなります。操作だけを拒否するには「読み取りだけ許可」を選んでください。" : "「拒否」を押すとこのサイトの読み取りの許可も消えます。読み取りを再び許可するには、対象のタブで拡張機能「鷺沢システム」を開き、「読取」を選んでください。";
/** アプリの許可に含まれるもの */
export const APP_PERMISSIONS = APP_OPERATE_HINT + "読み取りには配信も含まれ、現在と直前の映像・音声が AI に渡ります。" + APP_CONTROLS;
/** アプリの許可が及ぶ別のホスト */
export const reachWord = (hosts: readonly string[]): string => (hosts.length ? `別のホスト（${hosts.join("、")}）の会話も対象です。` : "");

/** 依頼元や担当の会話。同じ番号を取り違えないように、いつもホストの名前を付ける */
export const whoWord = ({ host, conversation_id: id, name }: Pick<PcReceiver, "host" | "conversation_id" | "name">): string => (name.startsWith(`${host}:`) ? name : `${host}:${name || id}`);
/** どの会話も担当していないタブとウインドウの、担当の名前 */
export const FREE_WORD = "未割当";
/** 拡張の画面の、担当を選ぶ欄と操作の説明に出す短い名前。チャットは番号、パートナーは名前。API の name は、チャットでは番号（別のホストなら「ホスト名:番号」）の後に題名を続けたもの */
export const shortWord = ({ host, conversation_id: id, name }: Pick<PcReceiver, "host" | "conversation_id" | "name">): string => (!name || [id, `${host}:${id}`].some((x) => `${name} `.startsWith(`${x} `)) ? id : name);
/** 担当を選ぶ欄の選択肢。今の担当（holder）が渡せる会話（list）になければ、パートナーなら先頭に、チャットならパートナーの後に足す。別のホストに同じ名前があるものだけ、ホスト名を付ける（wide）。title は、ホスト名と題名の分かる名前 */
export const receiverOptions = (list: readonly PcReceiver[], holder: PcReceiver | null): { id: string; name: string; title: string; wide: boolean }[] => {
  const isChat = (x: PcReceiver) => shortWord(x) === x.conversation_id;
  const partners = holder && isChat(holder) ? list.filter((x) => !isChat(x)).length : 0;
  const all = holder && !list.some((x) => x.id === holder.id) ? [...list.slice(0, partners), holder, ...list.slice(partners)] : list;
  const hosts = new Map<string, Set<string>>();
  for (const x of all) hosts.set(shortWord(x), (hosts.get(shortWord(x)) ?? new Set()).add(x.host));
  return all.map((x) => {
    const name = shortWord(x);
    const wide = (hosts.get(name)?.size ?? 0) > 1;
    return { id: x.id, name: wide ? `${x.host}:${name}` : name, title: whoWord(x), wide };
  });
};

/** 新しいタブで開いてよい URL。ページから来る値なので、http と https のほか（javascript: など）は null にする */
export const webUrl = (text: string): string | null => {
  const url = URL.parse(text);
  return url && /^https?:$/.test(url.protocol) ? url.href : null;
};
/** サイトの名前（拡張の siteOf が https:// を省いたもの）の URL */
export const siteUrl = (site: string): string => (site.startsWith("http://") ? site : `https://${site}`);

/** 「権限」の一覧の許可の名前 */
export const LOOKUP_WORDS: Readonly<Record<PcLookup, string>> = { tab_list: "全タブ一覧", history: "閲覧履歴", app_list: "全アプリ一覧", installed_apps: "インストール済みアプリ一覧" };
export const ATTACH_WORD = "未割当の取得";
/** 「権限」の、対象ごとの並びと文。lookups は出す順 */
export const PERMITS: Readonly<Record<PcFeature, { lookups: readonly PcLookup[]; title: string; rest: string; none: string; operateHint: string }>> = {
  chrome: { lookups: ["tab_list", "history"], title: "サイトの許可", rest: "未設定のサイト", none: "この一覧にサイトはありません。", operateHint: CHROME_OPERATE_HINT },
  apps: { lookups: ["app_list", "installed_apps"], title: "アプリの許可", rest: "未設定のアプリ", none: "個別に設定したアプリはありません。", operateHint: APP_OPERATE_HINT },
};
/** サイトごとの許可の一覧と、一括編集（PcSites.tsx） */
export const SITE_WORDS = {
  search: "サイトを検索",
  count: (n: number) => `${n}件`,
  /** 検索中に、件数の後に出す */
  hits: (n: number) => `該当 ${n}件`,
  noHit: "検索条件に合うサイトはありません。",
  noIcon: "アイコンなし",
  edit: (level: string) => `「${level}」のサイトを一括編集`,
  copy: (level: string) => `「${level}」のサイトをすべてコピー`,
  copied: (n: number) => `${n}件をコピーしました`,
  notCopied: "コピーできませんでした。一括編集を開き、文字を選択してコピーしてください。",
  // 編集
  field: (level: string) => `「${level}」のサイト（1 行に 1 つ）`,
  example: "example.com",
  bad: (n: number) => `サイト名の形式が正しくない行が ${n} 行あります。修正するか削除してください。`,
  line: (n: number) => `${n} 行目`,
  cancel: "キャンセル",
  review: "変更を確認",
  // 確認と適用
  reviewing: (level: string) => `「${level}」の変更を確認`,
  running: (level: string) => `「${level}」の変更を適用中`,
  added: "追加",
  moved: "ほかの許可から移動",
  removed: "削除",
  /** 後に、未設定のサイトの今の扱いが続く */
  rest: "削除すると未設定に戻ります。「未設定のサイト」は ",
  back: "編集に戻る",
  apply: (n: number) => `${n}件を適用`,
  retry: (n: number) => `残りの ${n}件を適用`,
  stop: "次のサイトから中止",
  close: "閉じる",
  what: "一括編集の適用",
  progress: (done: number, all: number) => `${done} / ${all}件`,
  partly: (all: number, done: number, left: number) => `${all}件のうち ${done}件を反映しました。残りは ${left}件です。`,
  all: "すべて反映しました。",
  nothing: "適用する変更はありません。",
  unsure: (site: string) => `${site} の変更が反映されたか分かりません。残りの適用前に自動で確認します。`,
  stale: (why: string) => `最新の許可を取得できません${why ? `（${why}）` : ""}。前回の取得内容を表示しています。`,
  changed: "許可が変わったので、まだ適用していません。変更を確認し、もう一度適用してください。",
  outside: "次のサイトは今回の変更対象外です。ほかの画面や拡張機能で変更した許可が残ります。",
  joined: "加わったサイト　",
  left: "外れたサイト　",
} as const;
export const HIDDEN_WORDS: Readonly<Record<string, string>> = { minimized: "最小化中" };
/** ウインドウのアプリの許可。表にない値は未設定として見せる */
const WINDOW_GRADES: Readonly<Record<string, Grade>> = { deny: GRADES.deny, read: GRADES.read, operate: GRADES.operate, closed: { name: "AI に渡せないアプリ", icon: "lock" } };
export const windowGrade = (permission: string): Grade => WINDOW_GRADES[permission] ?? { name: "未設定のアプリ", icon: GRADES.ask.icon };
