import { hhmm } from "../core/format.ts";

const JST_DAY = new Intl.DateTimeFormat("ja-JP", { timeZone: "Asia/Tokyo", year: "numeric", month: "numeric", day: "numeric" });
const JST_TIME = new Intl.DateTimeFormat("ja-JP", { timeZone: "Asia/Tokyo", hour: "2-digit", minute: "2-digit" });

/** 一覧の行の時刻（日本時間）: 今日なら「19:05」、今年なら「12/7」、前の年は「2025/12/7」。読めない時刻は "" */
export function chatWhen(iso: string | null | undefined, now: number): string {
  const t = iso ? Date.parse(iso) : NaN;
  if (Number.isNaN(t)) return "";
  const day = JST_DAY.format(t);
  if (day === JST_DAY.format(now)) return JST_TIME.format(t);
  const [y, rest] = [day.slice(0, 4), day.slice(5)];
  return y === JST_DAY.format(now).slice(0, 4) ? rest : day;
}
/** 違う日でも時刻まで出す（日本時間）: 今日なら「19:05」、ほかは「12/7 19:05」。読めない時刻は "" */
export function clockWhen(iso: string | null, now: number): string {
  const today = chatWhen(iso, now);
  return today.includes(":") ? today : hhmm(iso);
}
