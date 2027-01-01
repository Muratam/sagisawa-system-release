/** PC 操作の画面の文と、ランタイムの語の読み替え */
import type { PcAnswer, PcAsk, PcBack, PcComputerUse, PcProfile, PcReceiver } from "../core/api.ts";
import type { PcFeature } from "../core/session.ts";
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
export const BACK_LOOKS: Readonly<Record<PcBack["state"], Look>> = {
  closed: { tone: "off", word: "未起動" },
  signing: { tone: "warn", word: "サインイン待ち", note: " で Windows にサインインしてください。ロック中なら先に解除してください。5 分で中止します。" },
  starting: { tone: "run", word: "準備中" },
  open: { tone: "ok", word: "起動中" },
  waiting: { tone: "warn", word: "接続待ち", note: "「PC操作」の一覧で ComputerUse を接続すると、準備を続けます。" },
  failed: { tone: "bad", word: "準備に失敗", note: "「PC操作」の一覧で ComputerUse を停止してから接続し直してください。直らなければ、作業を保存して「終了」を押し、裏の画面を開き直してください。" },
  outdated: { tone: "warn", word: "開き直しが必要", note: "裏の画面が前の版のままです。中の作業を保存し、操作先のタスクトレイで青い「裏」のアイコンを右クリックして「終える…」を選んでから、開き直してください。" },
  stuck: { tone: "bad", word: "入力を停止中", note: "マウスボタンかキーを離せません。裏の画面を表示し、管理者の確認に答えるか、管理者権限のウインドウを閉じてください。直らなければ、作業を保存して「終了」を押し、裏の画面を開き直してください。" },
};

/** 許可の段階の名前。Chrome と Computer Use の設定・確認・一覧で共通 */
export const GRADE_WORDS = { deny: "拒否", ask: "確認", read: "読取", operate: "操作" } as const;
/** 短い名前を補う説明。なぞったときと読み上げに出す */
export const OPERATE_HINT = "「操作」は読み取りも許可します";

/** 確認のボタン */
export const answerWord = (answer: PcAnswer, ask: Pick<PcAsk, "needs" | "answer">): string =>
  ({ deny: ask.answer ? "許可を取り消す" : GRADE_WORDS.deny, read: ask.needs === "read" ? "読み取りを許可" : "読み取りだけ許可", operate: "操作も許可", once: "1 回だけ許可" })[answer];
/** 確認の画面で、何が起きるかを伝える文 */
export const askNote = (ask: Pick<PcAsk, "needs" | "feature" | "choices">): string => {
  const { needs, feature } = ask;
  return {
    read: LASTING + (feature === "computer_use" ? WITH_STREAM : "別のホストの会話も対象です。"),
    operate: LASTING + (feature === "computer_use" ? WITH_STREAM : "別のホストの会話も対象です。") + denyNote(ask),
    act: "許可すると、依頼元の会話がこの操作を 10 分以内に 1 回だけ実行できます。",
    upload: "許可すると、依頼元の会話がこのファイルを 10 分以内に 1 回だけ渡せます。",
    tabs: "許可すると、依頼元の会話が 10 分以内に 1 回だけ、全タブの一覧を読めます。あなたが開いたタブの題名と URL も含まれ、会話の記録に残ります。",
    history: "許可すると、依頼元の会話が 10 分以内に 1 回だけ、条件に合う閲覧履歴を読めます。渡した一覧は会話の記録に残ります。",
    stream: "タブの配信は拡張機能で許可します。操作先の Chrome で配信するタブを表示し、拡張「鷺沢システム」を開いて「配信を許可」を押してください。映像と音声は、すべてのチャットとパートナーが見られます。",
  }[needs];
};
/** 読み取りと操作の確認の近くに 1 度だけ出す短い注意 */
export const LASTING = "サイトやアプリの読み取り・操作への回答は「拒否」も含めて設定に残り、すべての会話に適用されます。";
/** 操作の依頼で「拒否」を押した結果。読み取りだけを残せるなら、その選び方も伝える。ほかの依頼では "" */
export const denyNote = ({ needs, choices }: Pick<PcAsk, "needs" | "choices">): string =>
  needs !== "operate" ? "" : choices.includes("read") ? "「拒否」を押すと読み取りもできなくなります。操作だけを拒否するには「読み取りだけ許可」を選んでください。" : "「拒否」を押すとこのサイトの読み取りの許可も消えます。戻すには「PC操作」の Chrome の設定の「権限」で、このサイトを「読取」にしてください。";
/** アプリの許可に含まれるもの */
export const WITH_STREAM = "読み取りの許可には、ウインドウの映像と音声の配信も含まれます。";
/** アプリの許可が及ぶ別のホスト */
export const reachWord = (hosts: readonly string[]): string => (hosts.length ? `別のホスト（${hosts.join("、")}）の会話も対象です。` : "");

/** 依頼元や担当の会話。同じ番号を取り違えないように、いつもホストの名前を付ける */
export const whoWord = ({ host, conversation_id: id, name }: Pick<PcReceiver, "host" | "conversation_id" | "name">): string => (name.startsWith(`${host}:`) ? name : `${host}:${name || id}`);
/** どの会話も担当していないタブとウインドウの、担当の名前 */
export const FREE_WORD = "未割当";
/** 担当を選ぶ欄の短い名前。チャットは番号、パートナーは名前。API の name は、チャットでは番号（別のホストなら「ホスト名:番号」）の後に題名を続けたもの */
const shortWord = ({ host, conversation_id: id, name }: PcReceiver): string => (!name || [id, `${host}:${id}`].some((x) => `${name} `.startsWith(`${x} `)) ? id : name);
/** 担当を選ぶ欄の選択肢。別のホストに同じ名前があるものだけ、ホスト名を付ける（wide）。title は、ホスト名と題名の分かる名前 */
export const receiverOptions = (all: readonly PcReceiver[]): { id: string; name: string; title: string; wide: boolean }[] => {
  const hosts = new Map<string, Set<string>>();
  for (const x of all) hosts.set(shortWord(x), (hosts.get(shortWord(x)) ?? new Set()).add(x.host));
  return all.map((x) => {
    const name = shortWord(x);
    const wide = (hosts.get(name)?.size ?? 0) > 1;
    return { id: x.id, name: wide ? `${x.host}:${name}` : name, title: whoWord(x), wide };
  });
};

export const LOOKUP_WORDS = { tab_list: "全タブ一覧", history: "閲覧履歴" } as const;
export const HIDDEN_WORDS: Readonly<Record<string, string>> = { minimized: "最小化中" };
/** ウインドウのアプリの許可 */
export const PERMISSION_WORDS: Readonly<Record<string, string>> = { read: GRADE_WORDS.read, operate: GRADE_WORDS.operate, deny: GRADE_WORDS.deny, closed: "AI に渡せないアプリ" };
