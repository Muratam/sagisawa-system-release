// ガイドカーソル（guide.js）のうち、拡張の側で行うこと。受け付けと、文書の間の取り次ぎと、担当や許可がなくなったときに消すこと。
//
// 表示の様子はページだけが持ち、ここでは覚えない。Service Worker が止まっても、ページが続きを描く。AI の操作ではないので、状況の控え（acts.js）にも、配信の操作（stream.js）にも入れない。
import { granted } from "./consent.js";
import { call, Gone, look, PAUSE, reach } from "./pages.js";
import { Refused, sleep } from "./turns.js";

export const guides = {
  async guide_cursor(owner, given, turn) {
    const { tab, anchor, animation, dismiss } = given;
    const refs = [...new Set([anchor, dismiss, ...(animation?.frames ?? [])].map((each) => each?.ref).filter(Boolean))];
    for (;;) {
      const top = await reach(owner, { tab }, turn, "read");
      try {
        const framed = await findFramed(owner, tab, top, refs, turn);
        await turn.check();
        await show(top, framed, given, turn);
        await turn.check(); // 出す間に停止されていたら、消す。
        return { tab, ok: true };
      } catch (error) {
        if (error.message === "stopped") endGuide(top.tabId);
        if (!(error instanceof Gone)) throw error;
        await sleep(PAUSE);
      }
    }
  },
};

// refs のうち、枠の中にある要素と、その文書。枠のサイトにも「読む」の許可が要る。
async function findFramed(owner, tab, top, refs, turn) {
  const documents = new Map(); // ref の英字（文書ごとに違う）→ 文書
  const framed = [];
  for (const ref of refs) {
    try {
      const letters = /^[a-z]+/.exec(ref)[0];
      if (!documents.has(letters)) documents.set(letters, await look(owner, { tab, ref }, turn, "read"));
      const found = documents.get(letters);
      const [outermost] = (found.above.at(-1)?.target ?? found.target).documentIds;
      if (outermost !== top.documentId) throw new Gone();
      if (!found.above.length) continue; // ページ自体の要素は、guide.js が確かめる。
      await call(found, "check", { ref }, turn, false);
      framed.push({ ref, found });
    } catch (error) {
      if (error instanceof Refused) error.more.ref = ref;
      throw error;
    }
  }
  return framed;
}

// 先に一番外側で始め、枠の中は外側から順に追い始める。中から届く位置を、外側が必ず受け取れるように。
async function show(top, framed, given, turn) {
  const id = crypto.randomUUID().slice(0, 8);
  const sites = [top, ...framed.map(({ found }) => found)].map(({ url }) => url);
  await call(top, "guide", { ...given, id, framed: framed.map(({ ref, found }) => ({ ref, index: found.above.at(-1).index })), sites }, turn, false);
  const dismissed = (given.dismiss ?? given.anchor)?.ref;
  const perch = (target, more) => call({ target }, "perch", { id, ...more }, turn, false);
  try {
    for (const { ref, found } of framed) {
      for (const { target, index } of found.above.slice(0, -1).reverse()) await perch(target, { ref, index });
      await perch(found.target, { ref, dismiss: ref === dismissed });
    }
  } catch (error) {
    endGuide(top.tabId); // 始めた後に、枠の中の要素がなくなった。
    throw error;
  }
}

// --- 取り次ぎ ---

chrome.runtime.onMessage.addListener(({ guided }, { tab, documentId }) => {
  if (!guided || !tab) return;
  if (guided.end) return void chrome.tabs.sendMessage(tab.id, { guided }).catch(() => {}); // 同じガイドカーソルを追う、すべての文書へ
  chrome.webNavigation.getFrame({ documentId }).then((frame) => frame?.parentDocumentId && chrome.tabs.sendMessage(tab.id, { guided }, { documentId: frame.parentDocumentId })).catch(() => {});
});

// --- 消す ---

// ダイアログなどで止まったページは応答しないので、待たない。
export const endGuide = (tabId) => void chrome.tabs.sendMessage(tabId, { guided: { end: true } }).catch(() => {});

const eachTab = async (work) => (await chrome.tabs.query({})).forEach(({ id }) => work(id));

// 停止
export const endGuides = () => eachTab(endGuide);

// 使っているサイトの許可が取り消されたら消す。
export const recheckGuides = () => eachTab(async (tabId) => {
  const sites = await chrome.tabs.sendMessage(tabId, { guided: { sites: true } }, { frameId: 0 }).catch(() => null);
  for (const site of sites ?? []) if (!(await granted(site, "read"))) return endGuide(tabId);
});
