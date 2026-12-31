// 操作ごとの状況の控え。応答がランタイムに届かなくても、後から結果を確かめられるようにする。画面（webui/chrome/History.tsx）にも出す。
//
// storage.session の acts に、古い順に { owner, act, who, operation, steps, at, end, site, target, state, reason, step } を残す。act は、呼び出した会話のあるホストが
// 付けた番号。会話の履歴はそのホスト（runtime/chrome/history.py）が残すので、ここの分は Chrome を終えるか、拡張を読み込み直すと消えてよい。
// 入力した値・URL の経路・ページの本文は残さない。
import "./address.js";
import { siteOf } from "./consent.js";
import { own, whoIs } from "./tabs.js";
import { inTurn, isoOf } from "./turns.js";

const KEEP = 300;
const LONG = 60; // 対象の名前の長さ

// 断った理由ごとの状況。ほかの理由では、操作していない（stopped）。
const STATES = {
  confirm: "asking", permission: "asking", held: "asking",
  declined: "refused", denied_site: "refused", secret: "refused", disallowed: "refused", ungranted: "refused",
  uncertain: "unknown", pending: "unknown", failed: "unknown", unstarted: "unknown", mixed: "unknown", paused: "unknown",
};
// download の断りに id があれば、押し終えてダウンロードが始まっている。
const stateOf = ({ error, more, result }) => (!error ? (result.wanted ? "stopped" : "done") : more?.id ? "done" : (STATES[error] ?? "stopped"));

// 成功でも、ダイアログが出て先へ進んでいないことを残す。skipped は、Chrome が出さずにキャンセルとして進めたもの。
function haltOf(result, operation, given) {
  if (operation === "dialog" && !("accept" in given)) return null;
  const dialogs = (result.results ?? [result]).map(({ dialog }) => dialog);
  if (dialogs.at(-1) && dialogs.at(-1).state !== "skipped") return "dialog"; // batch の途中で出たものは、後の手順で答えている。
  return dialogs.some((dialog) => dialog?.state === "skipped" && dialog.type !== "alert") ? "skipped" : null;
}

const change = (work) => inTurn("acts", async () => {
  const { acts } = await chrome.storage.session.get({ acts: [] });
  await chrome.storage.session.set({ acts: work(acts).slice(-KEEP) });
});

// Service Worker が途中で止まると、実行中だった操作の結果は分からない。
change((acts) => acts.map((each) => (each.state === "running" ? { ...each, state: "unknown" } : each)));

const nameOf = (target) => target?.name ?? target?.text ?? target?.role;
// 応答に対象がなければ、頼まれた指定（given）で代える。
function targetOf({ target, to, action }, given) {
  const name = maskText([target, to].map(nameOf).filter(Boolean).join(" → ") || action?.name || (given.name ?? given.text ?? given.label ?? ("tabs" in given ? (given.to?.who ?? chrome.i18n.getMessage("to_user")) : "")));
  return name.length > LONG ? name.slice(0, LONG) + "…" : name;
}

// work を行い、状況を控える。work の戻り値（operations.js の応答）に、控えた状況（note）を添えて返す。
export async function noted({ owner, act, operation, arguments: given }, work) {
  const aim = operation === "dialog" ? {} : given; // dialog の text は、対象ではなく入れる文
  const moves = operation === "open" || operation === "navigate";
  const tabs = moves ? [given] : await Promise.all((given.tabs ?? [given.tab]).map((number) => own(owner, number).catch(() => null)));
  const sites = new Set(tabs.map((tab) => siteOf((tab?.url || tab?.pendingUrl) ?? "")));
  const site = sites.size === 1 ? [...sites][0] : ""; // 別々のサイトのタブをまとめて渡すときは、1 つに決まらない。
  const mine = (each) => each.owner === owner && each.act === act;
  const begun = { owner, act, who: (await whoIs(owner)) || given.who, operation, steps: given.steps?.map(({ action }) => action), at: Date.now(), site, target: targetOf({}, aim), state: "running" };
  await change((acts) => [...acts.filter((each) => !mine(each)), begun]);
  const reply = await work();
  const { error, more, result } = reply;
  const reason = error ?? haltOf(result, operation, given);
  const note = { state: stateOf(reply), site, target: targetOf(more ?? result, aim), ...(reason && { reason }), ...(more?.step && { step: more.step }) };
  await change((acts) => acts.map((each) => (mine(each) ? { ...each, ...note, end: Date.now() } : each)));
  return { ...reply, note };
}

export async function history(owner) {
  const { acts } = await chrome.storage.session.get({ acts: [] });
  const mine = acts.filter((each) => each.owner === owner);
  return { acts: mine.map(({ act, state, site, target, reason, step, end }) => ({ act, state, site, target, reason, step, finished_at: end && isoOf(end) })) };
}
