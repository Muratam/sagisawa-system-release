/** 入力欄に添えたファイルと、その転送。下書きには保存しない。外したら転送を止めて、プレビューを解放する */
import { isImageCandidate, MAX_ATTACHMENTS, type Attachment } from "./attach.ts";

export type Attached = Attachment & {
  k: number;
  /** 宛先（add に渡したもの） */
  to: string;
  name: string;
  size: number;
  url: string | null;
  percent: number;
  controller: AbortController;
  up: Promise<void>;
};

/** 1 個を宛先に送り、添付の id を返す。update は進み具合 */
export type Upload = (file: File, signal: AbortSignal, update: (p: { percent: number }) => void, to: string) => Promise<string>;

function release(item: Attached) {
  item.controller.abort();
  if (item.url) URL.revokeObjectURL(item.url);
}

/** 宛先は add の to で分ける（個数の上限は宛先ごと）。changed は、並びか進み具合が変わるたびに呼ぶ */
export function createAttachments(say: (text: string) => void, send: Upload, changed: () => void) {
  let items: readonly Attached[] = [];
  let count = 0;
  const set = (next: readonly Attached[]) => {
    items = next;
    changed();
  };
  const add = (files: readonly File[], to: string) => {
    const room = Math.max(0, MAX_ATTACHMENTS - items.filter((x) => x.to === to).length);
    if (files.length > room) say(`画像とファイルは合わせて ${MAX_ATTACHMENTS} 個まで`);
    for (const file of files.slice(0, room)) {
      const k = ++count;
      const controller = new AbortController();
      const image = isImageCandidate(file);
      const update = (patch: Partial<Attached>) => {
        if (!controller.signal.aborted) set(items.map((x) => (x.k === k ? { ...x, ...patch } : x)));
      };
      const up = send(file, controller.signal, update, to).then(
        (id) => update({ id, percent: 100 }),
        (e) => update({ err: e instanceof Error ? e.message : String(e) }),
      );
      set([...items, { k, to, name: file.name, size: file.size, image, url: image ? URL.createObjectURL(file) : null, percent: 0, id: null, err: "", controller, up }]);
    }
  };
  /** 当てはまるものを外す */
  const drop = (match: (x: Attached) => boolean) => {
    if (!items.some(match)) return;
    items.filter(match).forEach(release);
    set(items.filter((x) => !match(x)));
  };
  return { add, drop, items: () => items };
}
