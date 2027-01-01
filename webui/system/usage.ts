/**
 * 右の欄の、このサーバーの使用量の取得と計算（表示は Usage.tsx）。出している間（on）だけ読み、隠れたら止め、戻ったらすぐ読む。
 * - ホストの計測: ランタイムから 1 秒ごと。応答を待ってから次を頼むので、要求は重ならない。CPU は累計で届くので、続けて読んだ 2 回の差から出す。止めていた間・失敗・ランタイムの再起動をまたぐ差は使わない
 * - 利用枠: 5 分ごと。取得の間隔と重複はランタイムが決め、取得中は控えを読んで終わりを待つ。読めなければ前の値と取得時刻を残す
 */
import { useEffect, useState, useSyncExternalStore } from "react";
import { asError, askLimits, getLimits, getMetrics, type HostMetrics, type Quota, type Quotas } from "../core/api.ts";
import { limitName } from "../core/model.ts";

type Ticks = HostMetrics["cpu"];
export type { Quotas };
/** cpu は割合（2 回読むまで null）、at は読めた時刻（ミリ秒） */
export type HostUsage = Omit<HostMetrics, "cpu"> & { cpu: number | null; cores: number; at: number };

const METRICS_MS = 1000;
/** 読めないときに、次に読むまで。応答がこれより遅いときも、待ちながら前の値を古いと示す */
const METRICS_DOWN_MS = 5000;
const QUOTA_MS = 5 * 60_000;
const QUOTA_DOWN_MS = 30_000;
/** 取得の終わりを待つ間 */
const CHECK_MS = 2000;
/** 画面に出す AI と順番 */
export const PROVIDERS = ["claude", "codex", "agy"] as const;

const never = () => () => {};
const onVisibility = (run: () => void) => {
  document.addEventListener("visibilitychange", run);
  return () => document.removeEventListener("visibilitychange", run);
};
/** ブラウザのタブが見えているか */
export const useVisible = (): boolean => useSyncExternalStore(onVisibility, () => !document.hidden, () => false);

const eachSecond = (run: () => void) => {
  const id = setInterval(run, 1000);
  return () => clearInterval(id);
};
/** 今の時刻（UNIX 秒）。on の間だけ毎秒進む */
export const useSecond = (on: boolean): number => useSyncExternalStore(on ? eachSecond : never, () => Math.floor(Date.now() / 1000), () => 0);

/** 2 回分の累計から、その間の使用率（%）。進んでいないか、戻っていれば（ホストの再起動）null */
export function cpuPct(before: Ticks, now: Ticks): number | null {
  const [busy, total] = [now.busy - before.busy, now.total - before.total];
  return total > 0 && busy >= 0 ? Math.min(100, (busy * 100) / total) : null;
}

const hiddenFrom = (e: unknown) => asError(e).status === 403;

/** instance はこのサーバーのランタイムの識別子（読めていなければ ""）。failed は最後に読めなかったか、応答が遅れているか */
export function useHostMetrics(on: boolean, instance: string): { metrics: HostUsage | null; failed: boolean } {
  const [metrics, setMetrics] = useState<HostUsage | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!on || !instance) return;
    const stop = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let late: ReturnType<typeof setTimeout> | undefined;
    let before: Ticks | null = null;
    const read = async () => {
      const from = performance.now();
      let wait = METRICS_MS;
      late = setTimeout(() => setFailed(true), METRICS_DOWN_MS);
      try {
        const { cpu, memory, storage } = await getMetrics(instance, stop.signal);
        if (stop.signal.aborted) return;
        const pct = before && cpuPct(before, cpu);
        before = cpu;
        setMetrics((m) => ({ cpu: pct ?? m?.cpu ?? null, cores: cpu.core_count, memory, storage, at: Date.now() }));
        setFailed(false);
      } catch (e) {
        if (stop.signal.aborted) return;
        before = null;
        wait = METRICS_DOWN_MS;
        if (hiddenFrom(e)) setMetrics(null);
        setFailed(true);
      } finally {
        clearTimeout(late);
      }
      timer = setTimeout(read, Math.max(200, wait - (performance.now() - from)));
    };
    void read();
    return () => {
      stop.abort();
      clearTimeout(timer);
      clearTimeout(late);
    };
  }, [on, instance]);
  // 見る役で断られると、識別子も無くなる。前の値を出さない
  return { metrics: instance ? metrics : null, failed };
}

/** 控えの無い応答（ランタイムの再起動の後など）では、前に読めた値と取得時刻を残す */
export function keepQuotas(before: readonly Quotas[], now: readonly Quotas[]): Quotas[] {
  return PROVIDERS.flatMap((p) => {
    const x = now.find((q) => q.provider === p);
    const old = before.find((q) => q.provider === p);
    if (!x) return old ? [old] : [];
    return [x.limits || !old ? x : { ...x, limits: old.limits, fetched_at: old.fetched_at }];
  });
}

/** 次に取得を頼むまでの時間。前の取得の開始から数え、開き直しても間を空けすぎない */
export function quotaWait(list: readonly Quotas[], now: number): number {
  const starts = list.map((q) => Date.parse(q.started_at ?? "")).filter(Number.isFinite);
  const left = starts.length ? Math.min(...starts) + QUOTA_MS - now : QUOTA_MS;
  return Math.max(QUOTA_DOWN_MS, Math.min(QUOTA_MS, left));
}

/** instance はランタイムの識別子（読めていなければ ""）。failed は控えを読めなかったか */
export function useQuotas(on: boolean, instance: string): { quotas: readonly Quotas[]; failed: boolean } {
  const [quotas, setQuotas] = useState<readonly Quotas[]>([]);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!on || !instance) return;
    const stop = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const run = async (ask: boolean) => {
      let checking = false;
      let wait = QUOTA_DOWN_MS;
      try {
        const got = ask
          ? await Promise.all(PROVIDERS.map((provider) => askLimits(instance, provider, stop.signal)))
          : await getLimits(instance, stop.signal);
        if (stop.signal.aborted) return;
        checking = got.some((q) => q.checking);
        wait = checking ? CHECK_MS : quotaWait(got, Date.now());
        setQuotas((old) => keepQuotas(old, got));
        setFailed(false);
      } catch (e) {
        if (stop.signal.aborted) return;
        if (hiddenFrom(e)) setQuotas([]);
        setFailed(true);
      }
      timer = setTimeout(() => void run(!checking), wait);
    };
    void run(true);
    return () => {
      stop.abort();
      clearTimeout(timer);
    };
  }, [on, instance]);
  return { quotas, failed };
}

const HOUR = 3600;
const DAY = 24 * HOUR;
const WEEK = 7 * DAY;
/** 5 時間の枠の長さ */
const SHORT = 5 * HOUR;
/** 前の取得がこれより前なら「古い」と出す */
const STALE_MS = 2 * HOUR * 1000;

/** 画面の 1 本の帯。割合は 0〜100 */
export type Meter = {
  /** 枠の名前（「週」「5 時間」） */
  label: string;
  used: number;
  /** 今の目安: 取得した時刻に、枠の期間が過ぎていた割合。分からないか、リセット済みなら null */
  ideal: number | null;
  /** リセットまでの秒数。分からなければ null */
  left: number | null;
  /** リセットの時刻を過ぎた（割合は前の期間の値） */
  passed: boolean;
  resetsAt: string | null;
};
/** 画面の 1 行。pair は Antigravity の組で、5 時間と週を 2 本の帯にする。取れない枠は null */
export type Line = { kind: "one"; meter: Meter } | { kind: "pair"; group: AgyGroup; short: Meter | null; week: Meter | null };
export type AgyGroup = "gemini" | "claude-gpt";

const percent = (x: number) => Math.max(0, Math.min(100, x));

/** 枠の名前。モデルやグループごとの枠は、最後の空白より前がその名前。期間は枠の長さから出し、名前があれば週は省く */
function quotaLabel({ name, window_seconds: w }: Quota): string {
  if (!w || w % HOUR) return limitName(name);
  const span = w === WEEK ? "週" : w % DAY ? `${w / HOUR} 時間` : `${w / DAY} 日`;
  const group = name.slice(0, Math.max(0, name.lastIndexOf(" ")));
  return !group ? span : w === WEEK ? group : `${group} ${span}`;
}

function meterOf(x: Quota, fetchedAt: string | null, now: number): Meter {
  const reset = x.resets_at === null ? null : Date.parse(x.resets_at) / 1000;
  const left = reset === null ? null : reset - now;
  const passed = left !== null && left <= 0;
  const at = Date.parse(fetchedAt ?? "") / 1000;
  const ideal = reset === null || passed || !x.window_seconds || !Number.isFinite(at) ? null : percent(100 - ((reset - at) / x.window_seconds) * 100);
  return { label: quotaLabel(x), used: percent(x.used * 100), ideal, left: passed ? null : left, passed, resetsAt: x.resets_at };
}

const groupOf = (name: string): AgyGroup | null => (/^gemini\b/i.test(name) ? "gemini" : /^(claude|gpt)\b/i.test(name) ? "claude-gpt" : null);

/** 控え → 画面の行。now は今の時刻（UNIX 秒）。Claude のモデルごとの枠（名前が「モデル 期間」）は出さない。Antigravity の知らない組や期間は、1 枠 1 行のまま出す */
export function linesOf(q: Quotas, now: number): Line[] {
  const all = (q.limits ?? []).filter((x) => q.provider !== "claude" || !x.name.includes(" "));
  const meter = (x: Quota | undefined) => (x ? meterOf(x, q.fetched_at, now) : null);
  const pairs = (q.provider === "agy" ? (["gemini", "claude-gpt"] as const) : []).flatMap((group) => {
    const own = all.filter((x) => groupOf(x.name) === group);
    const short = own.find((x) => x.window_seconds === SHORT);
    const week = own.find((x) => x.window_seconds === WEEK);
    return short || week ? [{ group, short, week }] : [];
  });
  const paired = new Set(pairs.flatMap((p) => [p.short, p.week]));
  return [
    ...pairs.map((p): Line => ({ kind: "pair", group: p.group, short: meter(p.short), week: meter(p.week) })),
    ...all.filter((x) => !paired.has(x)).map((x): Line => ({ kind: "one", meter: meterOf(x, q.fetched_at, now) })),
  ];
}

/** 前に取得した時刻から長く経ったか。now は UNIX 秒 */
export const isStale = (q: Quotas, now: number): boolean => now * 1000 - Date.parse(q.fetched_at ?? "") > STALE_MS;

/** 残りの秒数 → 「1日20時間」。1 日に満たなければ分まで（「2時間30分」「15分」） */
export function leftText(seconds: number | null): string {
  if (seconds === null) return "不明";
  const minutes = Math.round(seconds / 60);
  if (minutes < 24 * 60) {
    const h = Math.floor(minutes / 60);
    const m = minutes % 60;
    return !h ? `${m}分` : m ? `${h}時間${m}分` : `${h}時間`;
  }
  const hours = Math.round(seconds / HOUR);
  return `${Math.floor(hours / 24)}日${hours % 24}時間`;
}
