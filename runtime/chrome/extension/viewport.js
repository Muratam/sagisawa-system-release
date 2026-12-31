// 表示サイズの変更。Chrome は debugger をつないでいる間だけ大きさを変え、外すと元に戻すので、変えている間つないだままにする。変わるのはそのタブだけで、窓は変わらない。
//
// 終え忘れても残らないように、そのタブへの操作が途切れたら戻す。通信の記録（network.js）とは同じ接続を分け合い、別々に終わる。
import { granted } from "./consent.js";
import { connected } from "./debug.js";
import { own } from "./tabs.js";
import { Refused, within } from "./turns.js";

const IDLE = 5 * 60 * 1000; // このタブを最後に操作してから、戻すまで

const views = new Map(); // Chrome でのタブの番号 → 変えている表示。戻した後も、理由（ended）を残す。

function finish(view, reason) {
  if (view.ended) return;
  view.ended = reason;
  clearTimeout(view.timer);
  view.stop();
}

function touch(view) {
  clearTimeout(view.timer);
  if (!view.ended) view.timer = setTimeout(() => finish(view, "timeout"), IDLE);
}

function begin(tabId, owner, number) {
  const view = { owner, number, ended: null };
  const stopped = new Promise((resolve) => (view.stop = resolve));
  view.started = new Promise((resolve, reject) => {
    view.closed = connected(tabId, async (send) => {
      view.send = send;
      resolve();
      await stopped;
      // 記録中は接続が残るので、自分で戻す。alert などが出ていると応答しないので、待たずに外す。
      send("Emulation.clearDeviceMetricsOverride").catch(() => {});
      send("Emulation.setTouchEmulationEnabled", { enabled: false }).catch(() => {});
    }).catch(reject);
  });
  views.set(tabId, view);
  return view;
}

export async function resize(tabId, owner, { tab, width, height = 800, scale = 0, mobile = false }, address, due) {
  let view = views.get(tabId);
  if (!view || view.ended) view = begin(tabId, owner, tab);
  view.address = address;
  try {
    await within(view.started, due, "stuck");
    if (view.ended) throw new Refused("stopped");
    await within(Promise.all([
      view.send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: scale, mobile }), // 0 は、画面のまま
      view.send("Emulation.setTouchEmulationEnabled", { enabled: mobile }),
    ]), due, "stuck");
  } catch (error) {
    finish(view, "failed");
    views.delete(tabId);
    throw error;
  }
  touch(view);
}

export async function restore(tabId) {
  const view = views.get(tabId);
  if (!view) return;
  finish(view, "asked");
  await view.closed;
}

export const viewOf = (tabId) => {
  const view = views.get(tabId);
  return { active: Boolean(view && !view.ended), ended: view?.ended ?? null };
};

// 会話がタブを操作するたびに呼ぶ。
export const touchView = (owner, number) => views.forEach((view) => view.owner === owner && view.number === number && touch(view));

// --- 終わらせるもの ---

chrome.debugger.onDetach.addListener(({ tabId }, reason) => {
  const view = views.get(tabId);
  if (view) finish(view, reason === "canceled_by_user" ? "canceled" : "closed");
});
chrome.tabs.onRemoved.addListener(drop);
chrome.tabs.onUpdated.addListener(async (tabId, { groupId }) => {
  const view = groupId !== undefined && views.get(tabId);
  if (view && !(await own(view.owner, view.number).catch(() => null))) drop(tabId); // グループの外に出た。
});

export function drop(tabId) {
  const view = views.get(tabId);
  if (view) finish(view, "closed");
  views.delete(tabId);
}

// 切断と緊急停止
export const endViews = () => views.forEach((view) => finish(view, "disconnected"));

// 最後に許可を確かめたページのサイトの許可が、取り消されたら戻す。今のページでは調べない。まだ許可していないサイトに移り、本人が答えている間に終わらないように。
export const noteAddress = (tabId, address) => views.has(tabId) && (views.get(tabId).address = address);
export const recheckViews = () => Promise.all([...views.values()].map(async (view) => view.address && !(await granted(view.address, "read")) && finish(view, "revoked")));
