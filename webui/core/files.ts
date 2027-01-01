/**
 * 鷺沢システムの会話のファイルの受け渡し。ランタイムは中身を小分けの base64 で受け渡す。
 * 中身はブラウザに保存しない（送受信の間と、画像を出している間だけメモリに置く）
 */
import { fitsFileLimit } from "./attach.ts";
import { SystemError, asError, beginFile, getFile, getPart, machineOf, refused, writeFile, type FileInfo } from "./api.ts";

/** 1 回に送る大きさ（base64 にする前）。Web サーバーが受け付ける本文の上限 256 KiB に収める */
export const CHUNK = 128 * 1024;
/** 続けて失敗してよい回数。別の機械とは、つなぎ直しに 1 分ほどかかることがある（間は 1 回ごとに 1 秒ずつ延びる） */
const TRIES = 3;
const AWAY_TRIES = 12;
/** 送る前に、つながっていないと分かった（窓口と中継の 424） */
const UNSENT = 424;

export function toBase64(bytes: Uint8Array): string {
  let out = "";
  for (let i = 0; i < bytes.length; i += 8192) out += String.fromCharCode(...bytes.subarray(i, i + 8192));
  return btoa(out);
}
export const fromBase64 = (data: string): Uint8Array<ArrayBuffer> => Uint8Array.from(atob(data), (c) => c.charCodeAt(0));

/** 出す名前と保存する名前。名前の一部を逆に見せる文字と制御文字を除き、区切りは _ にする */
// eslint-disable-next-line no-control-regex -- 制御文字を除く
export const safeName = (name: string): string => name.replace(/[\u0000-\u001f\u007f-\u009f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]/g, "").replace(/[\\/]/g, "_") || "file";

/** 断られたら終える。届いていないか、届いたか分からない失敗なら、間を置いて続ける（unsure は、直前に失敗したか） */
async function persist<T>(instance: string, signal: AbortSignal, wait: number, run: (unsure: boolean) => Promise<T>): Promise<T> {
  for (let failures = 0; ; ) {
    try {
      return await run(failures > 0);
    } catch (e) {
      signal.throwIfAborted();
      if (!(e instanceof SystemError) || (refused(e) && e.status !== UNSENT) || ++failures >= (machineOf(instance) ? AWAY_TRIES : TRIES)) throw e;
      await new Promise((r) => setTimeout(r, wait * failures));
      signal.throwIfAborted();
    }
  }
}

type Progress = (percent: number) => void;

/** 送れない大きさなら、理由を投げる */
export function checkSize(file: File) {
  if (!fitsFileLimit(file.size)) throw new Error("1 個 200 MiB まで");
}

/**
 * 会話に 1 個送り、id を返す。送り始めは、届いたか分からなければ失敗にする（同じファイルを二重に作らない）。
 * 中身は、届いたか分からなければランタイムが受け取った位置を聞いて、そこから続ける
 */
export async function uploadFile(instance: string, conversation: string, file: File, signal: AbortSignal, progress: Progress, wait = 1000): Promise<string> {
  checkSize(file);
  progress(0);
  let info = await beginFile(instance, conversation, file.name, file.size, signal);
  if (info.conversation_id !== conversation || info.size !== file.size) throw new Error("添付先の会話かファイルサイズが送信内容と一致しない");
  while (!info.ready) {
    info = await persist(instance, signal, wait, async (unsure) => {
      const now = unsure ? await getFile(instance, info.id, signal) : info;
      if (now.ready) return now;
      const part = await file
        .slice(now.received, now.received + CHUNK)
        .arrayBuffer()
        .catch(() => {
          throw new Error("ファイルを読めない。選び直す");
        });
      return writeFile(instance, now.id, now.received, toBase64(new Uint8Array(part)), signal);
    });
    progress(Math.floor((info.received * 100) / file.size));
  }
  return info.id;
}

/** 中身を全部読む。大きさが記録と違えば渡さない */
export async function downloadFile(instance: string, file: Pick<FileInfo, "id" | "size">, signal: AbortSignal, progress: Progress = () => {}, wait = 1000): Promise<Uint8Array<ArrayBuffer>[]> {
  const parts: Uint8Array<ArrayBuffer>[] = [];
  for (let offset = 0, more = true; more; ) {
    const part = await persist(instance, signal, wait, () => getPart(instance, file.id, offset, signal));
    const data = fromBase64(part.data);
    offset += data.length;
    more = part.more;
    if (part.next_offset !== offset || (more && !data.length) || (more ? offset >= file.size : offset !== file.size)) throw new Error("ファイルを正しく受け取れなかった");
    parts.push(data);
    progress(file.size ? Math.floor((offset * 100) / file.size) : 100);
  }
  return parts;
}

export const reasonOf = (e: unknown): string => asError(e).message;
