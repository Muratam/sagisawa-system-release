// ファイルの受け渡し。チャットの作業場所を読み書きするのは、チャットのあるホストのランタイム（api/chrome.py）。
// ここには、手順（operations.py の CARRIED）ごとに分けて届く。upload は attach・piece、download は download・take・leave。
//
// ダウンロードは Chrome が本人の「ダウンロード」フォルダに保存する。チャットの操作で始まったと確かめたものだけを、storage.session の
// 「download:持ち主:id」に Chrome での番号で残す。id は始めたチャットだけが使える。Chrome を終えるか、拡張を読み込み直すと消える。
import { siteOf } from "./consent.js";
import * as debug from "./debug.js";
import { dialogOn } from "./dialogs.js";
import { act, after, call, LOAD, look, PAUSE, reach, real, until } from "./pages.js";
import { adopt } from "./tabs.js";
import { Refused, sleep } from "./turns.js";

const MOST = 50 * 1024 * 1024; // 受け取る大きさの上限。api/chrome.py が使う files.py の MAX_COLLECT と同じ
const PIECE = 4 * 1024 * 1024; // download で 1 度に返す大きさ

// --- upload ---

const holding = new Map(); // 中身を溜めているページ。documentId → 送り先

// 切断か緊急停止。溜めた中身を捨てる。
export function discard() {
  for (const target of holding.values()) chrome.scripting.executeScript({ target, func: () => page.run("discard", {}, Infinity) }).catch(() => {});
  holding.clear();
}

// --- download ---

const saved = (owner, id) => `download:${owner}:${id}`;

// 自分の操作で始まったダウンロードの、Chrome の今の記録。
async function find(owner, id) {
  const key = saved(owner, id);
  const { [key]: number } = await chrome.storage.session.get(key);
  const [item] = number === undefined ? [] : await chrome.downloads.search({ id: number });
  if (!item) throw new Refused("download");
  return item;
}

// 保存されたファイルの中身。file: を読むのはここだけで、find が確かめた id からだけ場所を決める。
async function load(owner, id, range) {
  const { state, filename } = await find(owner, id);
  if (state !== "complete") throw new Refused("download");
  if (!(await chrome.extension.isAllowedFileSchemeAccess())) throw new Refused("file_access");
  // Windows の C:\dir は file:///C:/dir に、\\server\share は file://server/share にする。
  const path = /^([a-z]:|\\\\)/i.test(filename) ? filename.replaceAll("\\", "/") : filename;
  const start = path.startsWith("//") ? "file:" : path.startsWith("/") ? "file://" : "file:///";
  const response = await fetch(start + encodeURI(path).replace(/[?#]/g, encodeURIComponent), range && { headers: { Range: range } }).catch(() => null);
  if (!response) throw new Refused("unreadable");
  return response.arrayBuffer();
}

const encode = (data) => new Promise((resolve, reject) => {
  const reader = new FileReader();
  reader.onload = () => resolve(reader.result.slice(reader.result.indexOf(",") + 1));
  reader.onerror = () => reject(reader.error);
  reader.readAsDataURL(new Blob([data]));
});

// 押して、このタブから始まったダウンロードの id（ids）と、一緒に開いたタブ（more）を返す。デバッガーは、始まるまでの間だけつなぐ。
// Chrome は、どのタブから始まったかを downloads には出さない。そこで、このタブで始まったとデバッガーが知らせた URL か、このタブから開いた
// タブの URL と、同じ URL で作られたものを探す。同じ URL のものが知らせより多ければ、本人のものと区別できないので、どれも選ばない。
async function begin(owner, given, turn, end) {
  const { tabId, url: address, from } = await reach(owner, given, turn, "operate");
  // 別のサイトの枠で始まったダウンロードは、デバッガーが知らせない。押すとファイルだけが残るので、先に断る。
  if (from.page?.sites.some((site) => site !== siteOf(address))) throw new Refused("unframed");
  const { windowId } = await chrome.tabs.get(tabId);
  const [seen] = await chrome.tabs.query({ active: true, windowId });
  const urls = [];
  const tabs = [];
  const items = [];
  const named = (source, method, { url }) => source.tabId === tabId && method === "Page.downloadWillBegin" && urls.push(url);
  const opened = ({ sourceTabId, tabId: added, url }) => sourceTabId === tabId && (urls.push(url), tabs.push(added));
  const created = ({ id, url, finalUrl }) => items.push({ id, urls: [url, finalUrl] });
  const matching = (url) => items.filter((item) => item.urls.includes(url));
  chrome.debugger.onEvent.addListener(named);
  chrome.webNavigation.onCreatedNavigationTarget.addListener(opened);
  chrome.downloads.onCreated.addListener(created);
  let target;
  try {
    await debug.attached(tabId, async (send) => {
      await send("Page.enable");
      ({ target } = await real(owner, "click", { ...given, real: true, gesture: "click" }, turn, ({ box }) => debug.click(send, box)));
      while (!urls.some((url) => matching(url).length) && Date.now() < end && !dialogOn(tabId)) {
        await sleep(PAUSE);
        await turn.check().catch(() => { throw new Refused("uncertain", { target }); }); // もう押している。
      }
      await sleep(300); // 一緒に始まるものと、同じ URL の別のもの
    });
  } finally {
    chrome.debugger.onEvent.removeListener(named);
    chrome.webNavigation.onCreatedNavigationTarget.removeListener(opened);
    chrome.downloads.onCreated.removeListener(created);
  }
  if (urls.some((url) => matching(url).length > urls.filter((other) => other === url).length)) throw new Refused("mixed", { target });
  const mine = [...new Set(urls.flatMap(matching))];
  const ids = mine.map(() => crypto.randomUUID().slice(0, 8));
  await chrome.storage.session.set(Object.fromEntries(mine.map((item, at) => [saved(owner, ids[at]), item.id])));
  // ダウンロードのために開いたタブは、Chrome がすぐに閉じる。加える途中で閉じても、始まったものの id は返す。
  const added = tabs.length ? await adopt(owner, tabs, seen?.id).catch(() => []) : [];
  const more = added.length ? { opened: added } : {};
  if (!ids.length) throw new Refused("unstarted", { ...(await after(owner, given, target)), ...more });
  return { ids, more };
}

// 完了か end まで待つ。終わらなければ、今の様子。
async function follow(owner, id, turn, end) {
  for (;;) {
    const item = await find(owner, id);
    if (item.state === "interrupted") throw new Refused("interrupted", { cause: item.error });
    if (Math.max(item.totalBytes, item.bytesReceived) > MOST) throw new Refused("large", { size: Math.max(item.totalBytes, item.bytesReceived) });
    const complete = item.state === "complete";
    if (complete || Date.now() >= end) {
      const state = complete ? "complete" : !["safe", "accepted"].includes(item.danger) ? "held" : "downloading";
      return { id, name: item.filename.split(/[\\/]/).pop(), state, received: item.bytesReceived, size: complete ? item.fileSize : item.totalBytes > 0 ? item.totalBytes : null };
    }
    await sleep(200);
    await turn.check(); // end は turn の期限より前なので、ここで断るのは切断か緊急停止だけ。
  }
}

export const files = {
  // 名前とハッシュだけで本人の許可を確かめ、中身がそろっていれば入れる。足りなければ、続きの位置を wanted で返す。
  async attach(owner, given, turn) {
    const { wanted, target, how } = await act(owner, "attach", given, turn);
    if (wanted) return { wanted };
    return { ...(await after(owner, given, target)), files: given.files.map(({ name, size }) => ({ name, size })), how };
  },

  // 中身の一部。ページの JavaScript からは見えない所に溜める。
  async piece(owner, given, turn) {
    const found = await look(owner, given, turn, "operate");
    holding.set(found.documentId, found.target);
    try {
      await call(found, "hold", given, turn, false);
      await turn.check(); // 書く間に切れた。
    } catch (error) {
      discard();
      throw error instanceof Refused ? error : new Refused("moved");
    }
    return {};
  },

  async download(owner, given, turn) {
    const end = until(given, turn, LOAD);
    if (given.id) return follow(owner, given.id, turn, end);
    const { ids: [id, ...others], more } = await begin(owner, given, turn, end);
    if (others.length) more.others = others;
    try {
      return { ...(await follow(owner, id, turn, end)), ...more };
    } catch (error) {
      throw error instanceof Refused ? new Refused(error.message, { ...error.more, ...more, id }) : error;
    }
  },

  async take(owner, { id, offset }) {
    return { data: await encode(await load(owner, id, `bytes=${offset}-${offset + PIECE - 1}`)) };
  },

  // チャットの作業場所に保存した後。中身（hash）が同じときだけ、Chrome が保存したファイルと一覧の記録を消す。
  async leave(owner, { id, hash }) {
    const now = new Uint8Array(await crypto.subtle.digest("SHA-256", await load(owner, id)));
    const { id: number } = await find(owner, id);
    const same = [...now].map((byte) => byte.toString(16).padStart(2, "0")).join("") === hash;
    if (same) {
      await chrome.downloads.removeFile(number);
      await chrome.downloads.erase({ id: number });
    }
    await chrome.storage.session.remove(saved(owner, id));
    return { removed: same };
  },
};
