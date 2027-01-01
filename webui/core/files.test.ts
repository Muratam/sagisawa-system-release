import assert from "node:assert/strict";
import { afterEach, it, mock } from "node:test";
import type { FileInfo } from "./api.ts";
import { CHUNK, downloadFile, fromBase64, safeName, toBase64, uploadFile } from "./files.ts";

const INST = "0123456789abcdef".repeat(2);
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
const live = () => new AbortController().signal;
afterEach(() => mock.restoreAll());

/** ランタイムの受け取り方のまね。replies は要求ごとの応答の失い方（lost は受け取ったが応答が無い、drop は届かない） */
function runtime(size: number, replies: Record<number, "lost" | "drop" | 409> = {}) {
  const got: number[] = [];
  const calls: string[] = [];
  const info = (): FileInfo => ({ id: "f1", conversation_id: "SV1", source: "user", name: "a", size, type: "", received: got.length, ready: got.length === size, message_ids: [] });
  mock.method(globalThis, "fetch", async (_: string, init: RequestInit) => {
    calls.push(init.method ?? "GET");
    const how = replies[calls.length];
    if (how === "drop") throw new TypeError("network");
    if (how === 409) return json({ error: "断る" }, 409);
    if (init.method === "PUT") {
      const { offset, data } = JSON.parse(String(init.body)) as { offset: number; data: string };
      if (offset !== got.length) return json({ error: "位置が違う" }, 409);
      for (const b of fromBase64(data)) got.push(b);
    }
    if (how === "lost") throw new TypeError("network");
    return json(info());
  });
  return { got, calls };
}
const body = Uint8Array.from({ length: CHUNK * 2 + 5 }, (_, i) => (i * 7) % 256);

it("小分けの中身は元どおりにつながり、応答が失われても同じ所を二重に送らず、抜かしもしない", async () => {
  const cases: Record<number, "lost" | "drop">[] = [{}, { 2: "lost" }, { 3: "drop" }, { 3: "lost", 4: "drop" }];
  for (const replies of cases) {
    const r = runtime(body.length, replies);
    assert.equal(await uploadFile(INST, "SV1", new File([body], "a"), live(), () => {}, 0), "f1");
    assert.equal(toBase64(Uint8Array.from(r.got)), toBase64(body));
  }
});

it("送り始めの応答が無いか、断られたら、送り直さずに失敗にする", async () => {
  for (const [at, how] of [[1, "lost"], [1, 409], [2, 409]] as const) {
    const r = runtime(body.length, { [at]: how });
    await assert.rejects(uploadFile(INST, "SV1", new File([body], "a"), live(), () => {}, 0));
    assert.equal(r.calls?.length, at);
  }
});

it("ほかの会話のファイルとして返ったら、中身を送らない", async () => {
  const r = runtime(3);
  await assert.rejects(uploadFile(INST, "SV2", new File(["abc"], "a"), live(), () => {}, 0));
  assert.deepEqual(r.calls, ["POST"]);
});

it("受け取ったファイルは、記録の大きさと同じときだけ渡す", async () => {
  const serve = (cut: number) =>
    mock.method(globalThis, "fetch", async (url: string) => {
      const offset = Number(url.split("offset=")[1]);
      const part = body.slice(offset, Math.min(offset + 100_000, cut));
      return json({ id: "f1", data: toBase64(part), next_offset: offset + part.length, more: offset + part.length < cut });
    });
  const read = () => downloadFile(INST, { id: "f1", size: body.length }, live(), undefined, 0);
  serve(body.length);
  assert.equal(toBase64(new Uint8Array(await new Blob(await read()).arrayBuffer())), toBase64(body));
  serve(body.length - 1);
  await assert.rejects(read(), /正しく受け取れなかった/);
});

it("保存する名前から、拡張子を偽る文字と区切りを除く", () => {
  assert.deepEqual([safeName("a\u202egnp.exe"), safeName("../x\\y\n"), safeName("報告 1.pdf"), safeName("\u0000")], ["agnp.exe", ".._x_y", "報告 1.pdf", "file"]);
});
