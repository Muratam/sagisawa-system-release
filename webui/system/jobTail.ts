/** コマンドの長い出力を、末尾から読むための計算。読むのは Job.tsx の Output */
import type { Output } from "../core/api.ts";
import { fromBase64, toBase64 } from "../core/files.ts";

/** 一度に読む出力の量（バイト）。末尾もこの量だけ手前から読む */
export const STEP = 256 * 1024;

/** 末尾を読み始める位置。大きさが分からないか、残り（read より後）を一度に読める長さなら null */
export const tailFrom = (size: number | null | undefined, read = 0): number | null => (typeof size === "number" && size - read > STEP ? size - STEP : null);

/** 途中の位置から読んだ最初の分から、前の文字の残り（UTF-8 の 2 バイト目以降。多くて 3 バイト）を外す */
export function dropPartial({ data }: Pick<Output, "data">): Pick<Output, "data"> {
  const bytes = fromBase64(data);
  let n = 0;
  while (n < 3 && n < bytes.length && (bytes[n]! & 0xc0) === 0x80) n++;
  return n ? { data: toBase64(bytes.subarray(n)) } : { data };
}
