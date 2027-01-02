/**
 * 1 つのホストの、ランタイムの今の状態（/overview）。1 ページの中では、同じホストを見るもの（鷺沢システムの画面・パートナー）が 1 つを分け合い、同じものを重ねて読まない。
 * - 初めは全体を読み、次からは変わった会話とタスクだけが届くので、番号ごとに入れ替える。全体が届いたら（初めて・再起動した・長く離れた）丸ごと入れ替え、epoch を増やす
 * - 全体に入らない会話は、頼まれた番号だけ（fill）か、全部（all）を読んで足す
 */
import { asError, getCalls, getOverview, type Call, type Status, type Task } from "./api.ts";
import { isCallId, jobsAfter, mergeCalls, mergeTasks, type Jobs } from "./model.ts";

/** event は最後に読んだ番号、past は calls に終わったものも含めて全部の会話があるか */
export type Snapshot = { epoch: number; status: Status; event: number; calls: readonly Call[]; tasks: readonly Task[]; jobs: Jobs; past: boolean };
export type Feed = ReturnType<typeof createFeed>;

function createFeed(machine: string) {
  let snap: Snapshot | null = null;
  let epochs = 0;
  // 番号で読んでも無かった会話
  let absent = new Set<string>();
  // 最後に読めた要求を始めた時刻（読めなければ null）と、読んでいる途中の要求と、その次の要求
  let readAt: number | null = null;
  let running: { at: number; done: Promise<Snapshot> } | null = null;
  let next: Promise<Snapshot> | null = null;

  const load = async (): Promise<Snapshot> => {
    const from = snap;
    try {
      const { event_id: event, whole, jobs, conversations, tasks, ...status } = await getOverview(machine, from && { instance: from.status.instance, event_id: from.event });
      const old = snap;
      if (whole) {
        absent = new Set();
        return (snap = { epoch: ++epochs, status, event, calls: conversations, tasks, jobs: jobsAfter(old?.jobs ?? {}, jobs), past: false });
      }
      // 読む間に忘れた（403）ので、変わった分だけでは足りない
      if (!old) return await load();
      return (snap = { ...old, status, event, calls: mergeCalls(old.calls, conversations), tasks: mergeTasks(old.tasks, tasks), jobs: jobsAfter(old.jobs, jobs) });
    } catch (e) {
      const { status } = asError(e);
      if (status === 403) forget();
      // 前のランタイムの番号からは読めない
      if (status !== 409 || !from) throw e;
      snap = null;
      return load();
    }
  };
  const start = (): Promise<Snapshot> => {
    const at = performance.now();
    const done = load().then(
      (x) => {
        readAt = at;
        running = null;
        return x;
      },
      (e) => {
        readAt = null;
        running = null;
        throw e;
      },
    );
    running = { at, done };
    return done;
  };

  /** 今の状態を読む。age（ミリ秒）より新しいものが手元か途中にあれば、それを使う。0 なら、必ずこの後に始めた要求の結果を返す */
  const pull = (age: number): Promise<Snapshot> => {
    const since = performance.now() - age;
    if (running) {
      if (running.at > since) return running.done;
      return (next ??= running.done
        .catch(() => {})
        .then(() => {
          next = null;
          return start();
        }));
    }
    return snap && readAt !== null && readAt > since ? Promise.resolve(snap) : start();
  };

  /** 読んだ会話を足す。もうあるものは、変わった分として届いた方を残す。読む間に全体が入れ替わっていたら捨てる */
  const add = (from: Snapshot, more: readonly Call[], past: boolean): boolean => {
    if (snap?.epoch !== from.epoch) return false;
    const { calls } = snap;
    snap = { ...snap, calls: mergeCalls(calls, more.filter((c) => !calls.some((x) => x.id === c.id))), past: past || snap.past };
    return true;
  };
  /** ids のうち、まだ無い会話を読む。戻り値は ids の会話で、無いものは入らない */
  const fill = async (ids: readonly (string | null | undefined)[]): Promise<readonly Call[]> => {
    const from = snap;
    if (!from) return [];
    const wants = new Set(ids);
    const lack = from.past ? [] : [...wants].filter((id): id is string => isCallId(id ?? null) && !absent.has(id!) && !from.calls.some((c) => c.id === id));
    if (lack.length) {
      const more = await getCalls(from.status.instance, lack);
      if (add(from, more, false)) for (const id of lack) if (!more.some((c) => c.id === id)) absent.add(id);
    }
    return snap?.calls.filter((c) => wants.has(c.id)) ?? [];
  };
  /** 全部の会話を読む */
  const all = async (): Promise<void> => {
    const from = snap;
    if (from && !from.past) add(from, await getCalls(from.status.instance), true);
  };
  /** 見る役で断られた（403）。ユーザーとして全体を読み直すまで、何も残さない */
  function forget(): void {
    snap = null;
    readAt = null;
  }
  return { machine, now: (): Snapshot | null => snap, pull, fill, all, forget };
}

const feeds = new Map<string, Feed>();
/** machine は別のホストの名前（このホストなら ""） */
export function feedOf(machine: string): Feed {
  const feed = feeds.get(machine) ?? createFeed(machine);
  feeds.set(machine, feed);
  return feed;
}
