/** 時刻・文脈の使用率・大きさの表示 */

/** 「12/7 19:00」の形（日本時間。読めない時刻は ""） */
export function hhmm(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleString("ja-JP", { timeZone: "Asia/Tokyo", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

export type ContextUse = { pct: number; tone: "ok" | "warn" | "bad"; title: string };

/**
 * 文脈の使用量（トークン）→ 使用率（%）と色。60% 以上は注意、85% 以上は異常。量が無ければ null
 */
export function contextPct(c: { used: number; max: number } | null | undefined): ContextUse | null {
  if (!c || !(c.max > 0)) return null;
  const pct = Math.max(0, Math.min(100, Math.round((c.used * 100) / c.max)));
  const n = (x: number) => x.toLocaleString("ja-JP");
  return { pct, tone: pct >= 85 ? "bad" : pct >= 60 ? "warn" : "ok", title: `文脈 ${n(c.used)} / ${n(c.max)} トークン` };
}

/** バイト数を人が読める単位で（1024 ごと。10 より小さければ小数 1 桁）。null・負・有限でない数は ""。ファイル・DB の大きさはどれもこれ */
export function sizeText(n: number | null | undefined): string {
  if (n === null || n === undefined || !Number.isFinite(n) || n < 0) return "";
  if (n < 1024) return `${n} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let v = n / 1024;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i++;
  }
  // 9.96 KB のように丸めると 10.0 になる分は、整数の形にそろえる
  const t = v < 9.95 ? v.toFixed(1) : String(Math.round(v));
  return `${t} ${units[i]}`;
}
