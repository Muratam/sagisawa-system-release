// 配信しているタブの映像を、会話（AI）にも見せてよいか。本人が「断る」にしたサイトにいる間は見せない。本人の視聴は続く。
//
// storage.session の veiled が、見せないタブの Chrome での番号。配信していないタブも含める。後から配信を許可されたときに、調べ直さなくて済むように。
// 移るときは、始まった時点で見せるのをやめ、離れるときは、確定してから少し待つ。前のページの絵が、合成ホストに残っている間に見せないため。
import { refused } from "./consent.js";
import { inTurn, sleep } from "./turns.js";

const LINGER = 1000;

const latest = new Map(); // タブ → 最後の判定。待っている間に、また移ったことが分かるように。

export const readVeiled = async () => (await chrome.storage.session.get({ veiled: [] })).veiled;

const veil = (tab, on) => inTurn("veiled", async () => {
  const veiled = await readVeiled();
  if (veiled.includes(tab) !== on) await chrome.storage.session.set({ veiled: on ? [...veiled, tab] : veiled.filter((id) => id !== tab) });
});

async function judge(tab, address) {
  const turn = {};
  latest.set(tab, turn);
  if (await refused(address)) return veil(tab, true);
  await sleep(LINGER);
  if (latest.get(tab) !== turn) return;
  latest.delete(tab);
  await veil(tab, false);
}

const judgeAll = async () => (await chrome.tabs.query({})).forEach(({ id, url }) => judge(id, url ?? ""));

const { onBeforeNavigate, onCommitted, onErrorOccurred } = chrome.webNavigation;
onBeforeNavigate.addListener(async ({ tabId, frameId, url }) => !frameId && (await refused(url)) && judge(tabId, url));
onCommitted.addListener(({ tabId, frameId, url }) => !frameId && judge(tabId, url)); // 転送で、始まりと違うサイトに着くことがある。
onErrorOccurred.addListener(async ({ tabId, frameId }) => { // 移るのをやめた。
  const tab = !frameId && (await chrome.tabs.get(tabId).catch(() => null));
  if (tab) judge(tabId, tab.url ?? "");
});
chrome.tabs.onRemoved.addListener((id) => veil(id, false));
chrome.storage.local.onChanged.addListener(({ sites }) => sites && judgeAll());
judgeAll();
