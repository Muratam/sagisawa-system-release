/** 畳んだ 1 行（Fold.tsx の FoldRow）の形と、ツール・コマンドの行に出す文 */
import type { Job, JobDetail, JobState, Step } from "../core/api.ts";
import { hhmm } from "../core/format.ts";
import { CUT, jobEnded, jobWord, wasCut } from "../core/model.ts";

/** 畳んだ行のアイコン */
type FoldIcon = "terminal" | "file" | "agent" | "bell" | "settings";

/**
 * 裏の作業の印。run: 動いている、done: 終わった、fail: 失敗で終わった、
 * stop: 失敗ではなく、外から止めた（再起動で止めたコマンド。status はその文）
 */
export type BgMark = { state: "run" | "done" | "fail" | "stop"; status: string | null };

export type FoldItem = {
  key: string;
  icon: FoldIcon;
  name: string;
  /** wait: 結果を待っているツール、err: 結果がエラー */
  tone: "plain" | "wait" | "err";
  /** 開くと出す区切り */
  parts: { label: string; text: string }[];
  /** 裏の作業の印（裏で動いた呼び出しの行だけ。ほかは null） */
  bg: BgMark | null;
  /** 見出しの説明。full はなぞったときと開いたときに出す全文（text と同じなら無し） */
  desc: { text: string; full?: string } | null;
  /** 見出しの後に 1 行で出す、本文の 1 行目。開いても残す */
  peek?: string;
  /** 起動の時刻（裏の作業の経過の起点。無ければ ""） */
  at: string;
};

/**
 * 見出しに名前を出さない行。説明のある「shell」だけ（アイコンで分かる）。
 * 名前は読み上げに残し、なぞると説明の前に付けて出す
 */
export const nameHidden = (it: Pick<FoldItem, "name" | "desc">): boolean => it.name === "shell" && it.desc !== null;

/** 経過とかかった時間を出し始める秒数 */
const ELAPSED_FROM = 5;

/**
 * 経過とかかった時間の書き方。始まりの時刻 at から now まで。5 秒より前・時刻が読めない・時計がずれて負なら null。
 * 60 秒より前は「10s」、1 時間より前は「1m 05s」、それより後は「1h 02m」（秒は落とす）
 */
export function elapsedText(at: string, now: number): string | null {
  const t = Date.parse(at);
  if (!at || Number.isNaN(t) || Number.isNaN(now)) return null;
  const sec = Math.floor((now - t) / 1000);
  if (sec < ELAPSED_FROM) return null;
  const two = (n: number) => String(n).padStart(2, "0");
  if (sec < 60) return `${sec}s`;
  if (sec < 3600) return `${Math.floor(sec / 60)}m ${two(sec % 60)}s`;
  return `${Math.floor(sec / 3600)}h ${two(Math.floor(sec / 60) % 60)}m`;
}

const TOOLS: Readonly<Record<string, string>> = { shell: "shell", jobs: "コマンドの一覧", output: "コマンドの出力", stop: "コマンドの停止", open_image: "画像を開く", web_search: "Web 検索", web_fetch: "ページを開く", generate_image: "画像の生成" };
const ICONS: Readonly<Record<string, FoldItem["icon"]>> = { open_image: "file", web_search: "settings", web_fetch: "settings", generate_image: "settings" };
/** ツールの名前。知らない名前は AI の CLI が付けたままなので、長さと、行を崩す文字を抑える */
export function toolName(tool: string): string {
  if (Object.hasOwn(TOOLS, tool)) return TOOLS[tool]!;
  const name = tool.replace(/[\p{C}\p{Z}]+/gu, " ").trim();
  // スマホの 1 行に収まる幅（半角 40 字、全角 20 字）
  let width = 0;
  const short = [...name].filter((c) => (width += c > "\u10ff" ? 2 : 1) <= 40).join("");
  return !name ? "名前の無いツール" : width > 40 ? `${short}…` : name;
}

/** ツールの 1 件を、畳んだ行にする。state は、番号のあるコマンドの様子（stateOf。分からなければ undefined）。入力と出力は経過に無く、番号があれば開いた中（Job.tsx の JobBody）で読む。別のコマンドの番号を持つ行（出力の読み取りと停止）だけ、この行の結果と時刻を先に出す。cut は、そのコマンドを再起動で止めたか */
export function toolItem(x: Step, key: string, known: JobState | undefined, cut = false): FoldItem {
  const job = x.background ? known : undefined;
  const word = known === "failed" ? jobWord("failed") : { running: "実行中", done: x.background && x.job_id !== null ? "裏で実行を始めた" : "終了", failed: "失敗", unknown: "終わりを確認できなかった" }[x.state];
  const time = [hhmm(x.at), x.ended_at ? hhmm(x.ended_at) : ""].filter(Boolean).join(" 〜 ");
  const number = x.job_id === null ? "" : `#${x.job_id}`;
  return {
    key,
    icon: (Object.hasOwn(ICONS, x.tool) ? ICONS[x.tool] : undefined) ?? (Object.hasOwn(TOOLS, x.tool) ? "terminal" : "settings"),
    name: toolName(x.tool),
    tone: x.state === "running" ? "wait" : x.state === "failed" || (x.returncode && !cut) ? "err" : "plain",
    parts: x.tool === "shell" && x.job_id !== null ? [] : [{ label: "", text: [x.returncode === null ? word : cut ? CUT : `${word}（コード ${x.returncode}）`, time].filter(Boolean).join("・") }],
    bg: job && cut ? { state: "stop", status: CUT } : job ? { state: job === "running" ? "run" : job === "finished" && !x.returncode ? "done" : "fail", status: job === "unknown" || job === "failed" ? jobWord(job) : null } : null,
    desc: x.text || number ? { text: x.text || number } : null,
    at: x.at,
  };
}

/**
 * 終わったツールにかかった時間の文。実行中・結果不明・時刻が分からないものと、5 秒より短いものは null。
 * 裏のコマンドは呼び出しがすぐ終わるので、コマンド自体の時間（job は読んだ詳細）を使う
 */
export function tookText(x: Step, job: JobDetail | undefined): string | null {
  const own = x.background && x.job_id !== null;
  if (!own && x.state !== "done" && x.state !== "failed") return null;
  const [from, to] = own ? (job?.state === "finished" ? [job.started_at, job.finished_at] : []) : [x.at, x.ended_at];
  return from && to ? elapsedText(from, Date.parse(to)) : null;
}

/** 一覧のコマンドを、ツールの行と同じ畳んだ行にする。job は読んだ詳細、brief は一覧にある分（無ければ undefined） */
export function jobItem(n: number, state: JobState, job: JobDetail | undefined, brief: Job | undefined): FoldItem {
  const code = job?.returncode ?? null;
  const cut = wasCut(job);
  const bad = state === "failed" || state === "unknown" || (!!code && !cut);
  const live = !jobEnded(state);
  return { key: String(n), icon: "terminal", name: `#${n}`, tone: bad ? "err" : live ? "wait" : "plain", parts: [], bg: live ? { state: "run", status: null } : cut ? { state: "stop", status: CUT } : bad ? { state: "fail", status: jobWord(state, code) } : null, desc: { text: (job ?? brief)?.description || "コマンド" }, at: (job ?? brief)?.started_at ?? "" };
}

