// 埋め込みの枠（iframe）。操作の指定（frame か、枠の中の ref）が指す文書を決め、枠のサイトごとに許可を確かめる。
//
// 枠の中を使うには、枠のサイトに操作に要る許可（needs）が、外側のページすべてに「読む」が要る。
// 枠の要素と中の文書の対応は、外側から見た番号と、中から見た番号の両方で確かめる（embed.js）。
import "./address.js";
import { allow, granted, siteOf } from "./consent.js";
import { dialogOn, untilDialog } from "./dialogs.js";
import { call, Gone, ready } from "./pages.js";
import { Refused, within } from "./turns.js";

// 今のページの文書の全部。「戻る」のために残された前のページなどは除く。
export const framesOf = async (tabId) => ((await chrome.webNavigation.getAllFrames({ tabId })) ?? []).filter(({ documentLifecycle }) => documentLifecycle === "active");

// 枠の文書で、中身に触れない短い関数を呼ぶ。拡張が入れない文書か、ダイアログで止まっていれば undefined。
const peek = (tabId, documentId, func, due) =>
  untilDialog(tabId, within(chrome.scripting.executeScript({ target: { tabId, documentIds: [documentId] }, func }), Math.min(due, Date.now() + 2000), "stuck")).then(({ result }) => result?.[0].result, () => undefined);

// 外側から見た、自分の番号
const indexIn = () => Array.from({ length: parent.length }, (_, i) => i).find((i) => parent[i] === window) ?? -1;

// 指定が枠の中を指すなら、手掛かりになる文書（holder）。frame があれば、holder はその枠の要素がある文書。ページ自体を指すなら null。
// どの文書のものでもない ref は、関係のない許可を求める前に断る。argument は、断るときに伝える引数の名前。
export async function seatOf(tabId, given, turn, argument = given.frame && "frame") {
  const ref = given.frame ?? given.ref;
  if (!ref) return null;
  const letters = /^[a-z]+(?=[0-9]+$)/.exec(ref)?.[0];
  let read = false; // ページ自体の英字を確かめられたか。まだ許可がなければ、確かめられない。
  const looks = (await framesOf(tabId)).map(async (frame) => {
    const found = await peek(tabId, frame.documentId, () => (typeof serial === "string" ? serial : ""), turn.due);
    if (!frame.frameId) read = found !== undefined;
    if (found !== letters) throw new Gone();
    return frame;
  });
  const holder = letters && (await Promise.any(looks).catch(() => null));
  if (!holder && dialogOn(tabId)) return {}; // 止まっていて、どの文書か決められない。look が許可を確かめてから断る。
  if (!holder && (given.frame || read)) throw new Refused("stale", argument ? { argument } : {});
  if (given.frame) return { holder: holder.documentId, frame: given.frame };
  return holder?.frameId ? { holder: holder.documentId } : null;
}

// 許可を確かめるための URL。about:blank などは、中身を書いた文書のサイトとみなす。
async function addressOf(tabId, { url, documentId }, outer, turn) {
  if (/^https?:/.test(url)) return url;
  const origin = await peek(tabId, documentId, () => self.origin, turn.due);
  if (/^https?:/.test(origin)) return origin;
  if (origin === "null" && url === "about:srcdoc") return outer;
  throw new Refused("closed");
}

// ページ（top）から枠の文書まで下りる。above は、外側の文書と、その中での次の枠の番号。内側から順に並べる。
export async function descend(tab, top, { holder, frame }, needs, turn) {
  if (!holder) throw new Gone(); // 確かめる間に、ダイアログが閉じた。
  const { tabId } = top;
  const frames = await framesOf(tabId);
  const line = [];
  for (let id = holder; id && id !== top.documentId; ) {
    const each = frames.find(({ documentId }) => documentId === id);
    if (!each) throw new Gone();
    line.unshift(each);
    id = each.parentDocumentId;
  }
  const title = maskText(tab.title ?? "").slice(0, 100);
  const sites = [siteOf(top.url)];
  let found = top;
  const permit = async (each, needs) => {
    const url = await addressOf(tabId, each, found.url, turn);
    const from = { ...top.from, frame: each.frameId, page: { title, sites: [...sites] } };
    await allow(url, needs, from);
    return { url, from };
  };
  const enter = async (each, index, needs) => {
    const { url, from } = await permit(each, needs);
    const { documentId } = each;
    const target = { tabId, documentIds: [documentId] };
    await ready(target, top.from.owner, turn);
    sites.push(siteOf(url));
    found = { tabId, target, documentId, url, from, above: [{ target: found.target, index }, ...found.above] };
  };
  for (const [at, each] of line.entries()) {
    await enter(each, (await peek(tabId, each.documentId, indexIn, turn.due)) ?? -1, frame || at < line.length - 1 ? "read" : needs);
  }
  if (!frame) return found;
  const { index, src } = await call(found, "inner", { ref: frame }, turn, false);
  const children = await Promise.all(frames.filter(({ parentDocumentId }) => parentDocumentId === found.documentId).map(async (each) => ({ ...each, index: await peek(tabId, each.documentId, indexIn, turn.due) })));
  const child = await choose(children, index, src, (each) => permit(each, needs));
  await enter(child, index, needs);
  const now = await call(found.above[0], "inner", { ref: frame }, turn, false);
  if (now.index !== index || (await peek(tabId, child.documentId, indexIn, turn.due)) !== index) throw new Gone(); // 確かめる間に、枠が増減した。
  return found;
}

// index の枠の文書。許可がなく番号を聞けない枠は、残りから決め、permit で許可を求める。
async function choose(children, index, src, permit) {
  const sure = children.filter((each) => each.index === index);
  if (index >= 0 && sure.length) return sure[0];
  const rest = children.filter((each) => each.index === undefined || each.index === index);
  const same = rest.filter(({ url }) => siteOf(url) && siteOf(url) === siteOf(src));
  const likely = rest.length > 1 && same.length ? same : rest;
  if (!likely.length) throw new Gone(); // 枠が読み込み中
  for (const each of likely) await permit(each);
  if (likely.length > 1) throw new Refused("unframed");
  return likely[0];
}

// 操作する前に、外側の文書で枠が見えているかを確かめ、判定に使う外側の文を集める。
export async function outerOf({ above }, turn) {
  const words = [];
  for (const { target, index } of above) {
    const answer = await call({ target }, "outer", { index }, turn, false);
    if (answer.wait) return answer;
    words.push(...answer.words);
  }
  return { words };
}

// 本物の入力の前に、枠の中の点を、ページの表示範囲での点（box）に直す。外側の文書にも見張りを付ける。まだなら理由（wait）を返す。
export async function rise({ above }, box, kind, turn) {
  for (const { target, index } of above) {
    const answer = await call({ target }, "bring", { index, box, kind }, turn, false);
    if (answer.wait) return answer;
    ({ box } = answer);
  }
  return { box };
}

// 枠の中で操作した所（pointer.js）を、1 つ外側の文書に伝える。外側も、操作の前に許可を確かめて部品を入れた文書（descend）なので、受け取れる。
chrome.runtime.onMessage.addListener(({ pointed }, { tab, documentId }) => {
  if (!pointed || !tab) return;
  chrome.webNavigation.getFrame({ documentId }).then((frame) => frame?.parentDocumentId && chrome.tabs.sendMessage(tab.id, { pointed }, { documentId: frame.parentDocumentId })).catch(() => {});
});

// 撮る間、「読む」を許可された枠の秘密の欄も伏せる。返す関数で戻す。
export async function veilFrames(tabId, owner, turn) {
  const targets = [];
  await Promise.all((await framesOf(tabId)).filter(({ frameId }) => frameId).map(async (frame) => {
    const url = await addressOf(tabId, frame, "", turn);
    if (!(await granted(url, "read"))) return;
    const target = { tabId, documentIds: [frame.documentId] };
    const due = Math.min(turn.due, Date.now() + 3000);
    await ready(target, owner, { due });
    targets.push(target);
    await call({ target }, "veil", { on: true }, { due }, false);
  }).map((work) => work.catch(() => {}))); // 読み込み中か、応答しない枠
  return () => Promise.all(targets.map((target) => call({ target }, "veil", { on: false }, { due: Date.now() + 1000 }, false).catch(() => {})));
}
