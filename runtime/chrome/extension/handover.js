// タブの引き渡し。会話の操作（handover）と、本人が拡張の画面（webui/chrome/Passing.tsx）で押したものの両方。
//
// 本人のタブを渡せるのは、画面からの依頼だけ。会話の操作では、自分のタブを番号で指定するので、本人やほかの会話のタブには届かない。
// 渡す先のグループに入れた時点で、元の会話は使えなくなる。途中の操作が終わるのを待ち、記録や確認待ちを片付けてから、渡す先が使えるようにする。
import { forget } from "./consent.js";
import { passOn } from "./dialogs.js";
import { drop } from "./network.js";
import { grouped, holders, own, reassign, regroup, turnOf } from "./tabs.js";
import { inTurn, reasonOf, Refused } from "./turns.js";
import { drop as dropView } from "./viewport.js";

// 撮影の途中で渡すと、伏せた欄がそのまま残ることがある。
const unveil = (tabId) => chrome.scripting.executeScript({ target: { tabId }, func: () => typeof page !== "undefined" && page.run?.("veil", { on: false }, Infinity) }).catch(() => {});

async function pass(ids, to, idle) {
  await regroup(ids, to);
  await idle();
  for (const id of ids) {
    drop(id);
    dropView(id);
    passOn(id);
    unveil(id); // ダイアログなどで止まっていると応答しないので、待たない。
    await forget(id);
  }
  return reassign(ids, to);
}

export const handover = {
  // operations.js が tabs の全部の順番を待ってから呼ぶので、途中の操作はない。
  async handover(owner, { tabs, to }, turn) {
    if (to?.owner === owner) throw new Refused("self");
    const numbers = [...new Set(tabs)];
    const ids = [];
    for (const number of numbers) ids.push((await own(owner, number)).id);
    await turn.check();
    const given = await pass(ids, to, () => {});
    return { to: to?.who ?? null, tabs: numbers.map((tab, at) => ({ tab, number: given[at] ?? null })) };
  },
};

// 本人が選んだタブ（ids）を渡す。元の会話の操作を待たずにグループを移すので、続きの操作はそこで断られる。
async function give(ids, to) {
  const theirs = (await grouped()).find(({ owner }) => owner === to?.owner)?.ids ?? [];
  const moving = ids.filter((id) => !theirs.includes(id));
  if (!moving.length) return;
  const turns = (await holders(moving)).flatMap(({ owner, numbers }) => numbers.map((number) => turnOf(owner, number)));
  await pass(moving, to, () => inTurn(turns, () => {}));
}

// 画面から。{ handover: "groups" } は今グループのある会話、{ handover: { ids, to } } は引き渡し。
chrome.runtime.onMessage.addListener(({ handover: asked }, { url }, reply) => {
  if (!asked || url !== chrome.runtime.getURL("popup.html")) return;
  (asked === "groups" ? grouped() : give(asked.ids, asked.to)).then((result) => reply({ result }), (error) => reply({ error: reasonOf(error).reason }));
  return true;
});
