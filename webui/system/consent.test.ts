import assert from "node:assert/strict";
import { test } from "node:test";

/** 拡張の、一覧と未割当の取得の許可（runtime/chrome/extension/consent.js）。Chrome の保存領域だけを偽物にする */
type Ask = { id: string; owner: string; answer: string | null };
type Consent = {
  lookUp: (lookup: string, exact: unknown, conditions: unknown[], from: { owner: string; place?: number; request: string }) => Promise<void>;
  changeAsks: (change: (asks: Ask[], tell: unknown) => Ask[]) => Promise<void>;
  decided: (ask: Ask, answer: string, tell: unknown) => Ask;
  forget: (place: number, document?: string) => Promise<void>;
  loadAsks: () => Promise<Ask[]>;
};
const area = (kept: Record<string, unknown> = {}) => ({ get: (usual: object) => Promise.resolve({ ...usual, ...kept }), set: (more: object) => Promise.resolve(void Object.assign(kept, structuredClone(more))) });
Object.assign(globalThis, { chrome: { storage: { local: area(), session: area() }, permissions: { contains: () => Promise.resolve(true) }, i18n: { getMessage: (name: string) => name } } });
const path = "../../runtime/chrome/extension/consent.js";
const { lookUp, changeAsks, decided, forget, loadAsks } = (await import(path)) as Consent;

const from = (owner: string) => ({ owner, place: 7, request: `request-${owner}` });
const reasonOf = (work: Promise<void>) => work.then(() => "", (e: unknown) => (e as Error).message);
const answer = (owner: string, to: string) => changeAsks((asks, tell) => asks.map((x) => (x.owner === owner ? decided(x, to, tell) : x)));

test("一覧は、初めは断る。未割当の取得は、初めは尋ねる", async () => {
  assert.equal(await reasonOf(lookUp("tabs", {}, [], from("a"))), "disallowed");
  assert.equal(await reasonOf(lookUp("attach", "t1", [], from("a"))), "confirm");
});

test("許可は、尋ねた会話の同じ条件に 1 回だけ効く", async () => {
  await reasonOf(lookUp("attach", "t1", [], from("a")));
  await answer("a", "once");
  assert.equal(await reasonOf(lookUp("attach", "t1", [], from("b"))), "confirm");
  assert.equal(await reasonOf(lookUp("attach", "t2", [], from("a"))), "confirm");
  assert.equal(await reasonOf(lookUp("attach", "t1", [], from("a"))), "");
  assert.equal(await reasonOf(lookUp("attach", "t1", [], from("a"))), "confirm");
  await answer("a", "no");
  assert.equal(await reasonOf(lookUp("attach", "t1", [], from("a"))), "declined");
});

test("取得するタブがページを移っても残り、ほかに渡るか閉じると消える", async () => {
  await forget(7, "document");
  assert.notEqual((await loadAsks()).length, 0);
  await forget(7);
  assert.equal((await loadAsks()).length, 0);
});
