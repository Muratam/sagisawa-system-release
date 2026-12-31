const MiB = 1024 * 1024;
export const MAX_ATTACHMENTS = 8;
const MAX_FILE_MIB = 200;
const IMAGE_TYPES = ["image/png", "image/jpeg", "image/gif", "image/webp"];

export function isImageCandidate(file: Pick<File, "size" | "type">): boolean {
  return file.size > 0 && file.size <= 10 * MiB && IMAGE_TYPES.includes(file.type);
}

export type Attachment = { image: boolean; id: string | null; err: string };

export function fitsFileLimit(size: number): boolean {
  return size <= MAX_FILE_MIB * MiB;
}

export function sendState(text: string, items: readonly Attachment[]) {
  if (items.some((item) => item.err)) return { ok: false, why: "失敗した添付を ✕ で外してから送ってください" };
  return { ok: !!text.trim() || !!items.length, why: "" };
}
