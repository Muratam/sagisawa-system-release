// タブの担当。規則は 1 つで、タブが今入っている「管理しているグループ」の会話が、そのタブの担当になる。
//
// 本人がグループに入れる・外す・別のグループに移すのも、会話の操作（handover）も、本人の画面からの変更（manage.js）も、まずグループを動かし、follow で記録を合わせる。
// Chrome は、誰が動かしたかを教えない。会話の操作では自分のタブを番号で指定するので、会話が本人やほかの会話のタブを動かすことはない。
// グループから出た時点で、元の会話は使えなくなる（tabs.js の find）。途中の操作が終わるのを待ち、記録や確認待ちを片付けてから、移った先が使えるようにする。
import { forget } from "./consent.js";
import { passOn } from "./dialogs.js";
import { endGuide } from "./guides.js";
import { drop } from "./network.js";
import { arrange, numberIn, own, places, record, regroup, strays, turnOf } from "./tabs.js";
import { inTurn, Refused } from "./turns.js";
import { drop as dropView } from "./viewport.js";

const CALM = 500; // ドラッグの途中で、いったんグループから外れることがある。最後に変わってから、決めるまでの時間

// 撮影の途中で渡すと、伏せた欄がそのまま残ることがある。
const unveil = (tabId) => chrome.scripting.executeScript({ target: { tabId }, func: () => typeof page !== "undefined" && page.run?.("veil", { on: false }, Infinity) }).catch(() => {});

// 前の会話の操作が、どれも終わるまで待つ。
const idle = async (ids) => inTurn((await strays(ids)).flatMap(({ held }) => held.map(({ owner, number }) => turnOf(owner, number))), () => {});

// ids の担当を、今のグループに合わせる。違いだけを見るので、何度行っても同じ結果になる。
const follow = (ids) => arrange(async () => {
  const found = await strays(ids);
  for (const { id, held } of found) {
    if (!held.length) continue; // 本人のタブには、片付けるものがない。
    drop(id);
    dropView(id);
    passOn(id);
    endGuide(id);
    unveil(id); // ダイアログなどで止まっていると応答しないので、待たない。
    await forget(id);
  }
  await record(found);
});

export const handover = {
  // operations.js が tabs の全部の順番を待ってから呼ぶので、途中の操作はない。
  async handover(owner, { tabs, to }, turn) {
    if (to?.owner === owner) throw new Refused("self");
    const numbers = [...new Set(tabs)];
    const ids = [];
    for (const number of numbers) ids.push((await own(owner, number)).id);
    await turn.check();
    await regroup(ids, to);
    await follow(ids);
    const given = await Promise.all(ids.map((id) => (to ? numberIn(to.owner, id) : null)));
    return { to: to?.who ?? null, tabs: numbers.map((tab, at) => ({ tab, number: given[at] })) };
  },
};

// 本人が選んだタブ（ids）を渡す。to が null なら本人に戻す。元の会話の操作を待たずにグループを移すので、続きの操作はそこで断られる。
export async function give(ids, to) {
  const moving = (await places(ids)).filter(({ now }) => now !== (to?.owner ?? null)).map(({ id }) => id); // 本人が自分で作ったグループは崩さない。
  if (moving.length) await regroup(moving, to);
  await settle(ids);
}

async function settle(ids) {
  await idle(ids);
  await follow(ids);
}

// --- グループの変化 ---

const timers = new Map(); // タブ → 決めるまでのタイマー

function watch(id) {
  clearTimeout(timers.get(id));
  timers.set(id, setTimeout(() => {
    timers.delete(id);
    settle([id]);
  }, CALM));
}

chrome.tabs.onUpdated.addListener((id, { groupId }) => groupId !== undefined && watch(id));
chrome.tabs.onCreated.addListener(({ id, groupId }) => groupId !== chrome.tabGroups.TAB_GROUP_ID_NONE && watch(id));
chrome.tabs.query({}).then((all) => settle(all.map(({ id }) => id))); // Service Worker が止まっている間に変わったこと
