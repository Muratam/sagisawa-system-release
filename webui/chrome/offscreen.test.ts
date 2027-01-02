/** タブの配信（拡張の offscreen.js）が、読んでよいと確かめられないページの映像と音を出さず、黒い絵と無音に替えること。知らせより先にコマが届く順番は、本物の Chrome では狙って起こせないので、代役で確かめる */
import { deepEqual, equal } from "node:assert/strict";
import { it } from "node:test";

type Page = { documentId: string; count: number } | null;
type Message = { inspect?: { tab: number; opening: boolean } };
type Hear = (message: object, sender: null, reply: (answer: unknown) => void) => unknown;

const settle = () => new Promise((resolve) => setTimeout(resolve, 100));
/** 映像のコマと音の代役。offscreen.js が作る黒い絵と無音の名前は "" */
class Data {
  name = "";
  close() {}
}
class Frame extends Data {
  displayWidth = 1;
  displayHeight = 1;
  timestamp = 0;
}
const data = (name: string, kind: string) => Object.assign(kind === "video" ? new Frame() : new Data(), { name });

it("移った先を読んでよいと確かめるまで、届いたコマと音を黒い絵と無音に替える", { timeout: 10_000 }, async (test) => {
  let page: Page = { documentId: "A", count: 1 }; // stream.js の inspect の答え。読んではいけなければ null
  let hear!: Hear;
  const sent: string[] = [];
  let blanks = 0;
  const feeds = new Map<string, (value: object) => void>();
  const track = (kind: string) => ({ kind, stop() {}, addEventListener() {} });
  Object.assign(globalThis, {
    chrome: { runtime: { onMessage: { addListener: (each: Hear) => (hear = each) }, sendMessage: async ({ inspect }: Message) => (inspect ? page : undefined) } },
    RTCRtpSender: {},
    VideoFrame: Frame,
    AudioData: Data,
    OffscreenCanvas: class { getContext() {} },
    MediaStream: class { tracks: object[]; constructor(tracks: object[]) { this.tracks = tracks; } getTracks() { return this.tracks; } },
    MediaStreamTrackProcessor: class { readable: ReadableStream; constructor({ track: { kind } }: { track: { kind: string } }) { this.readable = new ReadableStream({ start: (to) => void feeds.set(kind, (value) => to.enqueue(value)) }); } },
    MediaStreamTrackGenerator: class { stop() {} writable = new WritableStream({ write: ({ name }: Data) => void (name ? sent.push(name) : blanks++) }); },
  });
  Object.defineProperty(globalThis, "navigator", { value: { mediaDevices: { getUserMedia: async () => ({ getTracks: () => [track("video"), track("audio")] }) } }, configurable: true });
  await import("../../runtime/chrome/extension/offscreen.js");
  const ask = (message: object) => new Promise((resolve) => hear(message, null, resolve));
  test.after(() => ask({ follow: [] })); // 取得をやめる。
  const arrive = async (name: string) => {
    for (const kind of ["video", "audio"]) feeds.get(kind)!(data(`${name}:${kind}`, kind));
    await settle();
  };
  const both = (...names: string[]) => names.flatMap((name) => [`${name}:video`, `${name}:audio`]);

  await ask({ capture: { tab: 1, id: "x", video: {} } });
  await arrive("始める前"); // 送り始める確かめが済むまでに届いた分
  await arrive("A");
  deepEqual(sent, both("A"));
  page = null; // 許可のないページに移った。知らせより先に、そのコマが届く。
  blanks = 0;
  await arrive("B");
  await arrive("B");
  equal(blanks, 5); // 移ったと分かったときにすぐ 1 つと、届いた分の代わり。前の絵が残らず、音も途切れない。
  page = { documentId: "C", count: 3 };
  await arrive("B の残り");
  await arrive("C");
  deepEqual(sent, both("A", "C"));
  page = { documentId: "D", count: 4 }; // 許可のあるページへ直に移った。
  await arrive("D");
  page = { documentId: "F", count: 6 }; // 確かめる間に、許可のないページ（E）を通った。
  await arrive("E か F");
  page = { documentId: "F", count: 8 }; // 確かめる間に、「戻る」で同じ文書に戻った。
  await arrive("F");
  await arrive("F の後");
  deepEqual(sent.slice(4, 6), both("D"));
  deepEqual(sent.some((name) => name.startsWith("E") || name.startsWith("B")), false);
});
