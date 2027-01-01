/**
 * 1 つのホストの PC 操作（Chrome と Computer Use）の状態と操作。画面は持たない。
 * - 状態は /overview の pc_revision が変わったときだけ読み直す（see）。書き込みの応答は済んだ後の姿なので、そのまま使う
 * - 操作は送り直さない。断られた（していない）のか、したか分からないのかを分けて残し、どちらでも状態を読み直す
 */
import { asError, getPcStatus, refused, type PcStatus, type SystemError } from "./api.ts";
import type { SystemState } from "./session.ts";

/** unsure は、したかどうか分からない（偽なら、していない）。reason はランタイムが付けた語 */
export type PcFailure = { text: string; unsure: boolean; reason: string };
export type PcState = {
  /** 最後に読めた状態（まだ無ければ null） */
  status: PcStatus | null;
  /** この機能を知らない版のランタイムか */
  old: boolean;
  /** 変わった後の状態を読めていない理由。あれば status は古い */
  error: SystemError | null;
  /** 結果を待っている操作 */
  acting: readonly string[];
  /** 操作ごとの最後の失敗。次に同じ操作をするか、clear で消える */
  failed: Readonly<Record<string, PcFailure>>;
};

const EMPTY: PcState = { status: null, old: false, error: null, acting: [], failed: {} };
/** 読めなかったときに、次に読むまで */
const RETRY_MS = 3000;
/** 操作先に届いていないか、操作先が断ったと分かるもの。理由の無い 5xx は、届いたか分からない */
const undone = (e: SystemError): boolean => refused(e) || ["away", "unknown", "failed"].includes(e.reason);

/** sync は、そのホストの今の状態（/overview）を読み直す */
export function createPc(changed: () => void, sync: () => void) {
  let now = EMPTY;
  let instance = "";
  // /overview で見た番号と、どの知らせまで読んだか、status を読んだときの起動の識別子
  let wanted = 0;
  let readFor = "";
  let statusAt = "";
  let reading = false;
  let again = false;
  let failedAt = 0;
  const shot = () => ({ state: now, run, act, clear, reload });
  const update = (more: Partial<PcState>) => {
    now = { ...now, ...more };
    view = shot();
    changed();
  };
  const covered = () => readFor === `${instance} ${wanted}` || (statusAt === instance && !!now.status && wanted <= now.status.revision);
  /** 先に始めた読み込みが後から届いても、新しい状態を戻さない */
  const adopt = (at: string, status: PcStatus) => {
    if (at !== instance || (statusAt === at && now.status && status.revision < now.status.revision)) return;
    statusAt = at;
    update({ status, error: null });
  };
  const read = async (): Promise<void> => {
    if (!instance || now.old) return;
    if (reading) {
      again = true;
      return;
    }
    reading = true;
    again = false;
    const [at, revision] = [instance, wanted];
    try {
      const status = await getPcStatus(at);
      readFor = `${at} ${revision}`;
      adopt(at, status);
      if (at === instance && now.error) update({ error: null });
    } catch (e) {
      failedAt = performance.now();
      if (at === instance) update({ error: asError(e) });
    }
    reading = false;
    // 読む間に変わったか、読み直しを頼まれた
    if (again || (!now.error && !covered())) void read();
  };
  /** ホストの状態が変わるたびに呼ぶ */
  const see = ({ status, error, hidden }: Pick<SystemState, "status" | "error" | "hidden">): void => {
    if (hidden) {
      readFor = statusAt = "";
      if (now.status || now.old) update(EMPTY);
      return;
    }
    if (error || !status) return;
    instance = status.instance;
    const old = status.pc_revision === undefined;
    if (old !== now.old) update(old ? { ...EMPTY, old } : { old });
    if (old) return;
    wanted = status.pc_revision!;
    if (now.error ? performance.now() - failedAt > RETRY_MS : !reading && !covered()) void read();
  };
  const reload = (): void => void read();
  const clear = (key: string): void => {
    if (!now.failed[key]) return;
    update({ failed: Object.fromEntries(Object.entries(now.failed).filter(([k]) => k !== key)) });
  };
  /** 操作を 1 回だけ送る。key は操作の対象、what は「接続」など。できなければ null で、理由は failed に残す */
  async function run<T>(key: string, what: string, send: (instance: string) => Promise<T>): Promise<T | null> {
    const at = instance;
    if (!at || now.acting.includes(key)) return null;
    clear(key);
    update({ acting: [...now.acting, key] });
    let failure: PcFailure | null = null;
    try {
      return await send(at);
    } catch (e) {
      const err = asError(e);
      const unsure = !undone(err);
      failure = { text: unsure ? `「${what}」の結果が分かりません。${err.message}${err.reason ? "" : "。再度操作する前に、現在の状態を確認してください。"}` : `「${what}」に失敗しました。${err.message}`, unsure, reason: err.reason };
      sync();
      void read();
      return null;
    } finally {
      update({ acting: now.acting.filter((k) => k !== key), ...(failure ? { failed: { ...now.failed, [key]: failure } } : {}) });
    }
  }
  /** 状態を変える操作。できたか */
  const act = async (key: string, what: string, send: (instance: string) => Promise<PcStatus>): Promise<boolean> => {
    const at = instance;
    const status = await run(key, what, send);
    if (status) adopt(at, status);
    return !!status;
  };
  let view = shot();
  return { view: () => view, see };
}
export type PcStore = ReturnType<typeof createPc>;
export type Pc = ReturnType<PcStore["view"]>;
