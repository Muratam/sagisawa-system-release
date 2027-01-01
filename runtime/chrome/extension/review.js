// 本人に尋ねていること（consent.js の asks）を、本人の画面に見せる形にし、答えを受け付ける。
//
// revision は、見せるものの全部と、見せない照合用の値（print）などから作る印。答えに付けてもらい、見せた内容から変わっていれば許可しない。
import { addressOf, changeAsks, decided, loadAnswers, loadAsks, LOOKUPS, settleAsks, ungranted } from "./consent.js";
import { allowSite } from "./permits.js";
import { Refused } from "./turns.js";

const text = (name) => chrome.i18n.getMessage(name);

const CHOICES = { read: ["deny", "read", "operate"], operate: ["deny", "operate"], stream: ["deny"] }; // ほかは 1 回だけの許可。配信は、対象のタブで拡張の画面を開かないと許可できない。
const needsOf = ({ kind, needs, important }) => (kind === "site" ? needs : kind === "stream" ? kind : important.lookup ? LOOKUPS[important.lookup] : important.files ? "upload" : "act");

// 重要操作とファイルと一覧の取得の中身。枠の中のことなら、外側のページの題名も出す。
const contentOf = ({ page, important: { name, lookup, files = [], final = false, title, text: said = "", fields = [], omitted = 0 } }) => ({
  action: lookup ? text(`op_${lookup}`) : files.length ? [text("op_attach"), name].filter(Boolean).join(": ") : name,
  final, title: [...new Set([page?.title, title])].filter(Boolean).join(" › "), text: said, fields, omitted, files: files.map(({ name, size }) => ({ name, size })),
});

async function show(ask) {
  const { id, kind, owner, who, request, site = "", page, answer = null, until = null, important, chosen = false } = ask;
  const needs = needsOf(ask);
  const view = {
    id, owner, who: who ?? "", site, needs, inside: page?.sites ?? [], choices: answer ? ["deny"] : (CHOICES[needs] ?? ["deny", "once"]), answer, until,
    ungranted: kind === "site" && (await ungranted(addressOf(site), needs)), content: kind === "act" ? contentOf(ask) : null,
  };
  const data = new TextEncoder().encode(JSON.stringify([view, page?.title, important?.print, chosen]));
  const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", data), 0, 8);
  return { ...view, requests: request ? [request] : [], revision: [...hash].map((each) => each.toString(16).padStart(2, "0")).join("") };
}

// まだ答えられるもの。許可したが使われていないものは、取り消せる。
const open = ({ kind, answer }) => !answer || (kind === "act" && answer === "once");

export const readAsks = async () => Promise.all((await loadAsks()).filter(open).map(show));

// 本人の答え。断る（deny）のは、見せた内容から変わっていても受け付ける。
export async function resolve(id, revision, answer) {
  const deny = answer === "deny";
  await changeAsks(async (asks, tell) => {
    const ask = asks.find((each) => each.id === id);
    if (!ask) throw new Refused((await loadAnswers()).some((each) => each.id === id) ? "answered" : "gone");
    if (!open(ask) || (ask.answer && !deny)) throw new Refused("answered");
    const shown = deny || (await show(ask));
    if (!deny && shown.revision !== revision) throw new Refused(ask.chosen ? "answered" : "changed");
    if (!deny && !shown.choices.includes(answer)) throw new Refused("state");
    if (ask.kind !== "site") return asks.map((each) => (each === ask ? decided(ask, deny ? "no" : "once", tell) : each));
    await allowSite(ask.site, answer);
    return asks.map((each) => (each.kind === "site" && each.site === ask.site ? { ...each, chosen: each === ask } : each)); // 同じサイトを求めるほかの会話には、答えとして届けない。
  });
  await settleAsks();
}

// 確認からではなく、設定からサイトの段階を変える。前に確認で選んだ分も、答えとして届けない。
export async function changeSite(site, level) {
  await changeAsks((asks) => asks.map((ask) => (ask.kind === "site" && ask.site === site ? { ...ask, chosen: false } : ask)));
  await allowSite(site, level);
  await settleAsks();
}
