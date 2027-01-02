// ページが出すダイアログ（alert・confirm・prompt・ページを離れる確認）。
//
// 読んで答えられるのは、デバッガーをつないでいる間に出たものだけ。後からつないでも、Chrome は出ているものを教えず、答えも受け付けない。
// そこで、つないでいる間に出たら、閉じるまで接続を保つ（held）。閉じるのは、会話の答え・ユーザーの答え・タブを閉じたときなど。
// つないでいない間のものは、notice.js の知らせで種類と文だけが分かる（heard）。前に出ているタブならユーザーが答えるまで止まる。
// 裏のタブなら、Chrome は出さずに先へ進める（confirm はキャンセル、prompt は入力なしになる）。その分は passed に残し、操作の応答に載せる。
import "./address.js";
import { granted, siteOf, withdraw } from "./consent.js";
import { attached, connected, linked } from "./debug.js";
import { Refused, within } from "./turns.js";

const QUICK = 200; // これより早く閉じたら、Chrome が出さずに進めたとみなす。
const RECENT = 5000; // 出たきっかけとみなす、直前の操作からの時間

// どれも、Chrome でのタブの番号ごと。
const held = new Map(); // { id, type, message, initial: prompt の初めの値, foreign: 別のサイトの枠が出したか, readable: 文を返してよいか, group: 出したときのグループ, known: ここまでを調べ終えたか, cause: 押した物の名前, release }
const heard = new Map(); // { type, message, stopping: ページが止まっているか, timer }
const passed = new Map(); // { type, message }
const causes = new Map(); // { name, at }

const waiting = new Set(); // { tabId, stop }。ダイアログが出たら、待つのをやめる操作
const announce = (tabId) => waiting.forEach((each) => each.tabId === tabId && each.stop());

chrome.debugger.onEvent.addListener(async ({ tabId }, method, found) => {
  if (method === "Page.javascriptDialogClosed") release(tabId);
  if (method !== "Page.javascriptDialogOpening" || !linked(tabId)) return;
  release(tabId);
  const cause = causes.get(tabId);
  const dialog = { id: crypto.randomUUID().slice(0, 8), type: found.type, message: found.message, initial: found.defaultPrompt ?? "", known: false, cause: cause && Date.now() - cause.at < RECENT ? cause.name : "" };
  const closed = new Promise((resolve) => (dialog.release = resolve));
  held.set(tabId, dialog);
  connected(tabId, () => closed).catch(() => {});
  const tab = await chrome.tabs.get(tabId).catch(() => null);
  dialog.group = tab?.groupId;
  dialog.readable = await granted(found.url, "read"); // つないだまま、許可のないサイトへ移っていることがある。
  dialog.foreign = !tab || siteOf(found.url) !== siteOf(tab.url);
  dialog.known = true;
  if (held.get(tabId) === dialog) announce(tabId);
});

function release(tabId) {
  const dialog = held.get(tabId);
  if (!dialog) return;
  held.delete(tabId);
  dialog.release();
  withdraw(dialog.id);
}

// ダイアログで止まった入力の残り（work。ボタンを離すなど）が、動き出して終わるまでつないでおく。
const rests = new Set(); // { tabId, stop }
export async function finish(tabId, work) {
  const { promise, resolve } = Promise.withResolvers();
  const rest = { tabId, stop: resolve };
  rests.add(rest);
  try {
    await attached(tabId, () => Promise.race([work, promise]));
  } finally {
    rests.delete(rest);
  }
}

// 答えを待たずに外す。ダイアログは出たまま残り、ユーザーが答える。
function abandon(tabId) {
  release(tabId);
  rests.forEach((rest) => rest.tabId === tabId && rest.stop());
}

// ほかに渡したとき。前の会話の操作で出たものの記録を残さない。出たままなら、ユーザーが答える。
export function passOn(tabId) {
  abandon(tabId);
  passed.delete(tabId);
  causes.delete(tabId);
}

// 停止
export const releaseAll = () => new Set([...held.keys(), ...[...rests].map(({ tabId }) => tabId)]).forEach(abandon);

chrome.debugger.onDetach.addListener(({ tabId }) => release(tabId));
chrome.tabs.onUpdated.addListener((tabId, { groupId }) => {
  const group = held.get(tabId)?.group;
  if (group !== undefined && groupId !== undefined && groupId !== group) abandon(tabId); // 会話のグループの外に出た。
});

const drop = (tabId) => {
  clearTimeout(heard.get(tabId)?.timer);
  for (const each of [heard, passed, causes]) each.delete(tabId);
};
chrome.tabs.onRemoved.addListener((tabId) => (release(tabId), drop(tabId)));
chrome.webNavigation.onCommitted.addListener(({ tabId, frameId }) => frameId === 0 && drop(tabId));

chrome.runtime.onMessage.addListener(({ dialog }, { tab, frameId }) => {
  if (dialog === undefined || !tab || frameId) return;
  const before = heard.get(tab.id);
  clearTimeout(before?.timer);
  heard.delete(tab.id);
  if (!dialog) {
    if (before && !before.stopping && before.type !== "beforeunload") passed.set(tab.id, before);
    return;
  }
  const found = { type: String(dialog.type), message: String(dialog.message), stopping: false };
  found.timer = setTimeout(() => {
    found.stopping = true;
    announce(tab.id);
  }, QUICK);
  heard.set(tab.id, found);
});

// --- 応答の形 ---

const LONG = 2000;
const form = ({ id, type, message, initial, readable }, state) => ({
  state, ...(id && { id }), type, message: maskText(message.slice(0, LONG)) + (message.length > LONG ? "…" : ""),
  ...(readable && type === "prompt" && { default: secretLabel(message) && initial ? "***" : maskText(initial) }),
});

// 今出ていて、ページを止めているもの。なければ null。
export function dialogOn(tabId) {
  const dialog = held.get(tabId);
  if (dialog && !dialog.known) return null; // 調べ終えたら announce で知らせる。
  if (dialog) return dialog.foreign ? form({ type: dialog.type, message: "" }, "manual") : form(dialog.readable ? dialog : { ...dialog, message: "" }, "open"); // 枠の中は、サイトの許可を確かめていない。
  return heard.get(tabId)?.stopping ? form(heard.get(tabId), "manual") : null;
}

// サイトの許可を確かめた後に呼ぶ。文を返せるようにする。
export function reveal(tabId) {
  if (held.has(tabId)) held.get(tabId).readable = true;
}

// 操作の間に出たもの。Chrome が出さずに進めたものも含む。
export const dialogOf = (tabId) => dialogOn(tabId) ?? (passed.has(tabId) ? form(passed.get(tabId), "skipped") : null);

// 操作を始める前に呼ぶ。
export const forgetPassed = (tabId) => passed.delete(tabId);

// ユーザーに見せるために、押す物の名前を覚える。
export const causedBy = (tabId, name) => causes.set(tabId, { name, at: Date.now() });

export function refuseStopped(tabId) {
  const dialog = dialogOn(tabId);
  if (dialog) throw new Refused("dialog", { dialog });
}

// work が終わるか、ダイアログが出てページが止まるまで待つ。止まったら { dialog }、終わったら { result }。止まっても work は続いている。
export async function untilDialog(tabId, work) {
  const { promise, resolve } = Promise.withResolvers();
  const entry = { tabId, stop: () => resolve({ dialog: dialogOn(tabId) }) };
  waiting.add(entry);
  if (dialogOn(tabId)) entry.stop();
  try {
    return await Promise.race([work.then((result) => ({ result })), promise]);
  } finally {
    waiting.delete(entry);
  }
}

// ページを離れる work の間に出る確認へ、答えられるようにする。確認は、ユーザーか本物の入力がページに触れた後にしか出ないので、そのときだけつなぐ。
export async function leaving({ id, url }, work) {
  const touched = async () => {
    const run = chrome.scripting.executeScript({ target: { tabId: id }, injectImmediately: true, func: () => navigator.userActivation.hasBeenActive });
    return (await within(run, Date.now() + 1000, "stuck"))[0].result;
  };
  causes.delete(id);
  const needed = url && (await granted(url, "read")) && (await touched().catch(() => false));
  return needed ? connected(id, work) : work();
}

// --- 答える ---

const text = (name) => chrome.i18n.getMessage(name);

// 答えるダイアログと、答えの中身。ユーザーに確かめることがあれば important に入れる。
// 確かめるのは、キャンセルと alert のほかのすべて。ページが確かめたいから出しているもので、文からは、害がないと判定できない。
export function prepare(tabId, { id, accept, text: typed }) {
  const dialog = held.get(tabId);
  if (dialogOn(tabId)?.state === "manual") throw new Refused("manual", { dialog: dialogOn(tabId) });
  if (!dialog || dialog.id !== id) throw new Refused("no_dialog", { dialog: dialogOn(tabId) });
  const { type, message, initial, cause } = dialog;
  const prompts = accept && type === "prompt";
  if (typed !== undefined && !prompts) throw new Refused("no_prompt");
  if (typed !== undefined && secretLabel(message)) throw new Refused("secret");
  const answer = { accept, ...(prompts && { promptText: typed ?? initial }) }; // 省くと、Chrome は初めの値ではなく空を入れる。
  if (!accept || type === "alert") return { cause, answer, important: null };
  const shown = [
    ["dialog_message", type === "beforeunload" ? text("dialog_unsaved") : message],
    ...(prompts ? [["dialog_text", secretLabel(message) ? "***" : answer.promptText]] : []),
    ...(cause ? [["dialog_cause", cause]] : []),
  ];
  const fields = shown.map(([name, value]) => ({ name: text(name), value: value.slice(0, LONG) + (value.length > LONG ? "…" : "") }));
  return { cause, answer, important: { name: text(type === "beforeunload" ? "dialog_leave" : "dialog_ok"), final: true, fields, dialog: id, print: JSON.stringify(["dialog", id, answer]) } };
}

// 答えを送る。確かめている間にユーザーが答えて、次のダイアログが出ていることもあるので、同じものかを直前に見る。
export async function reply(tabId, id, answer, due) {
  if (held.get(tabId)?.id !== id) throw new Refused("no_dialog", { dialog: dialogOn(tabId) });
  await connected(tabId, (send) => within(send("Page.handleJavaScriptDialog", answer), due, "uncertain")).catch((error) => {
    throw /No dialog/i.test(error.message) ? new Refused("no_dialog", { dialog: null }) : error;
  });
}
