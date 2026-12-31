// 本人の許可。サイトごとの段階と、重要操作の 1 回だけの許可。決められるのは拡張の画面（webui/chrome/）だけで、ランタイムからの操作では変えられない。
//
// storage.local の sites は { サイト: "deny"・"read"・"operate" }、newcomer は決めていないサイトの扱い（"ask"・"read"・"operate"）。
// Chrome 自体のサイトの権限（optional_host_permissions）も、本人が許可したときにそのサイトだけ求める。両方がそろって初めて使える。
// storage.session の asks は、本人に尋ねていること。画面はこれを表示し、答えを書く。
// 埋め込みの枠のことなら、枠の番号（frame）と、外側のページ（page: { title, sites: 外から順のサイト }）も付く。
//   サイト: { id, kind: "site", owner, tab, place, who, site, needs }。許可がそろうか断られると消える。place は Chrome でのタブの番号で、閉じたら消す。重要操作は、ページが移っても消す。
//   重要操作: { id, kind: "act", owner, tab, place, who, site, document, print, important, answer: null・"once"・"no", until }。important.files があれば、ファイルを渡すこと。
import { Refused, inTurn } from "./turns.js";

const RANK = { deny: 0, ask: 0, read: 1, operate: 2 };
const VALID = 10 * 60 * 1000; // 重要操作の答えが効く時間

// 許可の単位。www. の有無は区別しない。https の普通のポートのほかは、その違いも含む。
export function siteOf(address) {
  const url = URL.parse(address);
  if (!url || !/^https?:$/.test(url.protocol)) return "";
  const host = url.host.replace(/^www\./, "");
  return url.protocol === "https:" ? host : `http://${host}`;
}

// Chrome に求める権限。ポートは指定できないので、siteOf の方で区別する。
export function originsOf(address) {
  const { protocol, hostname } = new URL(address);
  const host = hostname.replace(/^www\./, "");
  const named = host.includes(".") && !/^[0-9.]+$|^\[/.test(host);
  return [`${protocol}//${host}/*`, ...(named ? [`${protocol}//www.${host}/*`] : [])];
}

export const EVERYWHERE = ["http://*/*", "https://*/*"];

export async function loadAsks() {
  const { asks } = await chrome.storage.session.get({ asks: [] });
  return asks.filter(({ until }) => !until || until > Date.now());
}

// 画面とここの両方が書くので、いつも読み直して変える。change は残す配列を返す。
export const changeAsks = (change) => inTurn("asks", async () => chrome.storage.session.set({ asks: change(await loadAsks()) }));

const identify = () => crypto.getRandomValues(new Uint32Array(1))[0].toString(36);

// siteOf が決めた名前の、代表の URL
export const addressOf = (site) => (site.startsWith("http://") ? site : `https://${site}`);

// 今の許可。"granted"・"denied"・""（まだ）。本人の段階と Chrome の権限の両方を見る。
async function standing(address, needs) {
  const { sites, newcomer } = await chrome.storage.local.get({ sites: {}, newcomer: "ask" });
  const level = sites[siteOf(address)] ?? newcomer;
  if (level === "deny") return "denied";
  return RANK[level] >= RANK[needs] && (await chrome.permissions.contains({ origins: originsOf(address).slice(0, 1) })) ? "granted" : "";
}

// 尋ねずに確かめる。
export const granted = async (address, needs) => siteOf(address) !== "" && (await standing(address, needs)) === "granted";

// needs は "read" か "operate"。許可がなければ、尋ねて断る。
export async function allow(address, needs, from) {
  const site = siteOf(address);
  if (!site) throw new Refused("closed");
  const now = await standing(address, needs);
  if (now === "granted") return;
  if (now === "denied") throw new Refused("denied_site", { site });
  await changeAsks((asks) => {
    const old = asks.find((ask) => ask.kind === "site" && ask.owner === from.owner && ask.site === site);
    return [...asks.filter((ask) => ask !== old), { id: old?.id ?? identify(), kind: "site", ...from, site, needs: old?.needs === "operate" ? "operate" : needs }];
  });
  throw new Refused("permission", { site, needs, ...(from.page && { inside: from.page.sites }) });
}

// サイトの段階か Chrome の権限が変わったときに、答えの出た分を消す。
export async function settleAsks() {
  const done = new Set();
  for (const { id, kind, site, needs } of await loadAsks()) if (kind === "site" && (await standing(addressOf(site), needs))) done.add(id);
  if (done.size) await changeAsks((asks) => asks.filter(({ id }) => !done.has(id)));
}

// タブが閉じたか、ページか枠（frame）が別の文書（document）に移ったときに、もう答えても効かない分を消す。
export async function forget(place, document = null, frame = 0) {
  const gone = (ask) => ask.place === place && (!document || (ask.kind === "act" && ask.document !== document && (!frame || ask.frame === frame)));
  if ((await loadAsks()).some(gone)) await changeAsks((asks) => asks.filter((ask) => !gone(ask)));
}

// 閉じたダイアログについて尋ねていたことを消す。
export async function withdraw(dialog) {
  const gone = (ask) => ask.important?.dialog === dialog;
  if ((await loadAsks()).some(gone)) await changeAsks((asks) => asks.filter((ask) => !gone(ask)));
}

// 重要操作の許可を使う。まだなければ、尋ねて断る。使った許可は、操作する前に消す。結果が分からなくても、同じ許可で 2 回は行わない。
// keep なら、許可があるかを見るだけで残す。
export async function consume(document, important, address, from, keep = false) {
  let answer = null;
  await changeAsks((asks) => {
    const found = asks.find((ask) => ask.kind === "act" && ask.owner === from.owner && ask.document === document && ask.print === important.print);
    answer = found?.answer ?? null;
    if (answer === "once" && !keep) return asks.filter((ask) => ask !== found);
    if (found) return asks;
    // 1 つのタブで尋ねるのは、最後の 1 つだけ。
    const others = asks.filter((ask) => !(ask.kind === "act" && ask.owner === from.owner && ask.tab === from.tab));
    return [...others, { id: identify(), kind: "act", ...from, site: siteOf(address), document, print: important.print, important, answer: null }];
  });
  if (answer === "once") return important.print;
  const { name, final } = important;
  throw new Refused(answer === "no" ? "declined" : "confirm", { action: { name, final } });
}

export const decide = (id, answer) => changeAsks((asks) => asks.map((ask) => (ask.id === id ? { ...ask, answer, until: Date.now() + VALID } : ask)));

// 今のページと、その中の枠（frames。ページ自体も含む）について尋ねていることに、本人が答えたか。サイトは、答えではなく実際の許可を見る。Chrome の確認に答えるまで使えないため。
export async function answered({ owner, tab, address, frames }) {
  const asks = (await loadAsks()).filter((ask) => ask.owner === owner);
  const site = siteOf(address);
  const asked = asks.find((ask) => ask.kind === "site" && ask.site === site);
  const now = site && (await standing(address, asked?.needs ?? "read"));
  if (now === "denied") throw new Refused("denied_site", { site });
  if (asked && now !== "granted") return false;
  if (asks.some((ask) => ask.kind === "site" && ask.page && ask.tab === tab && frames.some(({ frameId }) => frameId === ask.frame))) return false;
  const act = asks.find((ask) => ask.kind === "act" && frames.some(({ documentId }) => documentId === ask.document));
  if (act?.answer === "no") throw new Refused("declined");
  return !act || act.answer === "once";
}
