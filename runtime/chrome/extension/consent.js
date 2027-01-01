// 本人の許可。サイトごとの段階と、全タブ一覧と閲覧履歴の取得の扱いと、重要操作などの 1 回だけの許可。決められるのは、管理用の接続（manage.js）からと、配信だけは拡張の画面からで、会話の操作では変えられない。
//
// storage.local の sites は { サイト: "deny"・"read"・"operate" }、newcomer は決めていないサイトの扱い（"ask"・"read"・"operate"）。
// lookups は、全タブ一覧（tabs）と閲覧履歴（history）の取得の扱い（"deny"（初めの値）・"ask"・"always"）。閲覧履歴には Chrome の任意権限も要る。
// Chrome 自体のサイトの権限（optional_host_permissions）も、本人が許可したときにそのサイトだけ求める。両方がそろって初めて使える。
// storage.session の asks は、本人に尋ねていること。本人に見せる形と、答えの受け付けは review.js にある。
// 埋め込みの枠のことなら、枠の番号（frame）と、外側のページ（page: { title, sites: 外から順のサイト }）も付く。
//   サイト: { id, kind: "site", owner, tab, place, who, site, needs }。許可がそろうか断られると消える。place は Chrome でのタブの番号で、閉じたら消す。重要操作は、ページが移っても消す。
//   重要操作: { id, kind: "act", owner, tab, place, who, site, document, print, important, answer: null・"once"・"no", until }。important.files があれば、ファイルを渡すこと。
//     important.lookup（"tabs"・"browsing"・"visits"）があれば、全タブ一覧か閲覧履歴の取得で、タブには結び付かない（tab・place・document・site がない）。
//   配信: { id, kind: "stream", owner, tab, place, who, site, answer }。タブの映像と音の配信（stream.js）。request はソースの key。答えは stream.js がすぐに受け取って消す。
// どれも、答えを依頼した会話に届けられるなら、ランタイムが付けた番号（request）が付く。サイトの chosen は、本人がその確認で選んだこと。Chrome の権限がそろうまで、答えたことにはしない。
// storage.session の answers は、request のある依頼への本人の答え（{ id, request, owner, kind, tab, frame, site, needs, document, print, result: "allowed"・"denied" }）。会話が操作の応答で結果を知ると消える。
//   設定の変更やほかの会話への許可で済んだ依頼は、ここに入れずに asks から消す。ランタイムは、どちらにもない依頼を、知らせずに終える。
import { Refused, inTurn } from "./turns.js";

const RANK = { deny: 0, ask: 0, read: 1, operate: 2 };
const VALID = 10 * 60 * 1000; // 重要操作の答えが効く時間
const KEEP = 50; // 残す答えの数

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

export const loadAnswers = async () => (await chrome.storage.session.get({ answers: [] })).answers;

// いつも読み直して変える。change は残す配列を返す。本人が答えた依頼は、change に渡す tell で答えを残す。
export const changeAsks = (change) => inTurn("asks", async () => {
  let answers = await loadAnswers();
  const tell = ({ id, request, owner, kind, tab, frame, site, needs, document, print }, result) => {
    if (request) answers = [...answers.filter((each) => each.request !== request), { id, request, owner, kind, tab, frame, site, needs, document, print, result }].slice(-KEEP);
  };
  const asks = await change(await loadAsks(), tell);
  await chrome.storage.session.set({ asks, answers });
});

// 会話が、操作の応答で結果を知ったか、もう使えない答え（known が真を返すもの）を消す。
const learn = (known) => inTurn("asks", async () => {
  const answers = await loadAnswers();
  const left = answers.filter((each) => !known(each));
  if (left.length < answers.length) await chrome.storage.session.set({ answers: left });
});

// ランタイムに知らせる、番号のある依頼の全部を send に渡す。
export const reportAsks = (send) => inTurn("asks", async () => {
  const waiting = (await loadAsks()).filter(({ request, answer }) => request && !answer);
  send([...waiting, ...(await loadAnswers())].map(({ request, owner, result = null }) => ({ request, owner, result })));
});

// 停止。1 回だけの許可と、その確認は消す。サイトの確認は画面に残すが、答えは届けない。
export const abandon = () => inTurn("asks", async () => chrome.storage.session.set({ asks: (await loadAsks()).filter(({ kind }) => kind === "site").map(({ request: _, ...ask }) => ask), answers: [] }));

const identify = () => crypto.getRandomValues(new Uint32Array(1))[0].toString(36);

// siteOf が決めた名前の、代表の URL
export const addressOf = (site) => (site.startsWith("http://") ? site : `https://${site}`);

// 本人が書いたサイト（URL でもよい）の、siteOf での名前。サイトでなければ空
export const siteNamed = (text) => siteOf(text) || siteOf(addressOf(text));

// このサイトの、Chrome の権限があるか。
export const permitted = (address) => chrome.permissions.contains({ origins: originsOf(address).slice(0, 1) });

async function levelOf(address) {
  const { sites, newcomer } = await chrome.storage.local.get({ sites: {}, newcomer: "ask" });
  return sites[siteOf(address)] ?? newcomer;
}

// 今の許可。"granted"・"denied"・""（まだ）。本人の段階と Chrome の権限の両方を見る。
async function standing(address, needs) {
  const level = await levelOf(address);
  if (level === "deny") return "denied";
  return RANK[level] >= RANK[needs] && (await permitted(address)) ? "granted" : "";
}

// 本人は許可したのに、Chrome の権限がないか。
export const ungranted = async (address, needs) => RANK[await levelOf(address)] >= RANK[needs] && !(await permitted(address));

// 尋ねずに確かめる。
export const granted = async (address, needs) => siteOf(address) !== "" && (await standing(address, needs)) === "granted";

// 本人が「断る」にしたサイトか。
export const refused = async (address) => (await chrome.storage.local.get({ sites: {} })).sites[siteOf(address)] === "deny";

// needs は "read" か "operate"。許可がなければ、尋ねて断る。
export async function allow(address, needs, from) {
  const site = siteOf(address);
  if (!site) throw new Refused("closed");
  const now = await standing(address, needs);
  if (now) await learn((each) => each.kind === "site" && each.owner === from.owner && each.site === site && (now === "denied" || RANK[needs] >= RANK[each.needs]));
  if (now === "granted") return;
  if (now === "denied") throw new Refused("denied_site", { site });
  let request;
  await changeAsks((asks) => {
    const old = asks.find((ask) => ask.kind === "site" && ask.owner === from.owner && ask.site === site);
    request = old?.request ?? from.request;
    return [...asks.filter((ask) => ask !== old), { id: old?.id ?? identify(), kind: "site", ...from, request, chosen: old?.chosen, site, needs: old?.needs === "operate" ? "operate" : needs }];
  });
  throw new Refused("permission", { site, needs, request_id: request, ...(from.page && { inside: from.page.sites }) });
}

// 全タブ一覧（tabs）と閲覧履歴（history）の、今の扱い（choice）と、要る Chrome の権限があるか（granted）。どちらも Chrome の権限の名前と同じ。
export const LOOKUPS = { tabs: "tabs", browsing: "history", visits: "history" }; // 操作の名前ごとの、許可の単位
export async function readLookups() {
  const { lookups } = await chrome.storage.local.get({ lookups: {} });
  const names = [...new Set(Object.values(LOOKUPS))];
  return Object.fromEntries(await Promise.all(names.map(async (name) => [name, { choice: lookups[name] ?? "deny", granted: await chrome.permissions.contains({ permissions: [name] }) }])));
}

// 全タブ一覧か閲覧履歴を、1 回読んでよいか。毎回確認なら、同じ条件の許可を 1 つ使う。なければ、尋ねて断る。
// exact は、読む範囲を決める値の全部。conditions は、それを本人に見せる形（[文言の名前, 値] の一覧）にしたもので、断りにも入れる。shown は、本人にだけ見せる項目を同じ形で返す。
// 許可は exact が同じ取得にだけ効く。conditions は秒までしか出さないなど、丸めてあるので照らさない。
export async function lookUp(lookup, exact, conditions, from, shown = () => []) {
  const { choice, granted } = (await readLookups())[LOOKUPS[lookup]];
  if (choice === "deny") throw new Refused("disallowed");
  if (!granted) throw new Refused("ungranted");
  if (choice === "always") return;
  const fields = [...(await shown()), ...conditions].map(([name, value]) => ({ name: chrome.i18n.getMessage(name), value }));
  const name = conditions.map(([name, value]) => `${chrome.i18n.getMessage(name)}: ${value}`).join("・");
  await consume(null, { name, lookup, fields, print: JSON.stringify([lookup, exact]) }, null, from);
}

// サイトの段階か、一覧の取得の扱いか、Chrome の権限が変わったときに、答えの出た分を消す。
export async function settleAsks() {
  const done = new Map();
  const lookups = await readLookups();
  for (const { id, kind, site, needs, important } of await loadAsks()) {
    if (important?.lookup && lookups[LOOKUPS[important.lookup]].choice !== "ask") done.set(id, "");
    const now = kind === "site" && (await standing(addressOf(site), needs));
    if (now) done.set(id, now === "granted" ? "allowed" : "denied");
  }
  if (!done.size) return;
  await changeAsks((asks, tell) => {
    for (const ask of asks) if (ask.chosen && done.has(ask.id)) tell(ask, done.get(ask.id));
    return asks.filter(({ id }) => !done.has(id));
  });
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
  let request;
  let known = () => false;
  await changeAsks((asks) => {
    const found = asks.find((ask) => ask.kind === "act" && ask.owner === from.owner && ask.document === document && ask.print === important.print);
    answer = found?.answer ?? null;
    request = found?.request ?? from.request;
    if (answer) known = (each) => each.request === request;
    if (answer === "once" && !keep) return asks.filter((ask) => ask !== found);
    if (found) return answer ? asks : asks.map((ask) => (ask === found ? { ...ask, request } : ask));
    // 1 つのタブで尋ねるのは、最後の 1 つだけ。タブに結び付かない取得は、条件ごとに尋ねる。
    known = (each) => each.kind === "act" && each.owner === from.owner && each.tab === from.tab && (from.tab !== undefined || each.print === important.print);
    return [...asks.filter((ask) => !known(ask)), { id: identify(), kind: "act", ...from, site: address ? siteOf(address) : undefined, document, print: important.print, important, answer: null }];
  });
  await learn(known);
  if (answer === "once") return important.print;
  const { name, final } = important;
  const action = { name, final };
  throw answer === "no" ? new Refused("declined", { action }) : new Refused("confirm", { action, ...(address && { site: siteOf(address) }), request_id: request });
}

// 配信の許可を尋ね、本人の答え（"once"・"no"）があれば受け取る。前から尋ねている（asked）のに消えていれば "gone"。待っている間に、タブがほかに渡された。
export async function askStream(from, asked) {
  // つなぎ直しなどで同じ番号をもう一度尋ねるとき、前の答えが残っていると、ランタイムがそれを今の答えと取り違える。
  if (!(await loadAsks()).some(({ request }) => request === from.request)) await learn(({ request }) => request === from.request);
  let answer;
  await changeAsks((asks) => {
    const found = asks.find((ask) => ask.kind === "stream" && ask.request === from.request);
    answer = found ? found.answer : asked ? "gone" : null;
    if (found) return answer ? asks.filter((ask) => ask !== found) : asks;
    return asked ? asks : [...asks, { id: identify(), kind: "stream", ...from, answer: null }];
  });
  return answer;
}

// 待っている（waiting）もののほかの配信の確認と、もう頼まれていない（wanted にない）ものへの答えを消す。どちらも key の一覧。
export async function keepStreams(wanted, waiting) {
  const over = (ask) => ask.kind === "stream" && !waiting.includes(ask.request);
  if ((await loadAsks()).some(over)) await changeAsks((asks) => asks.filter((ask) => !over(ask)));
  await learn((each) => each.kind === "stream" && !wanted.includes(each.request));
}

// 本人が答えた（"once"・"no"）後の ask
export function decided(ask, answer, tell) {
  tell(ask, answer === "once" ? "allowed" : "denied");
  return { ...ask, answer, until: Date.now() + VALID };
}

// 今のページと、その中の枠（frames。ページ自体も含む）について尋ねていることに、本人が答えたか。サイトは、答えではなく実際の許可を見る。Chrome の確認に答えるまで使えないため。
export async function answered({ owner, tab, address, frames }) {
  const asks = (await loadAsks()).filter((ask) => ask.owner === owner);
  const site = siteOf(address);
  const asked = asks.find((ask) => ask.kind === "site" && ask.site === site);
  const now = site && (await standing(address, asked?.needs ?? "read"));
  if (now === "denied") {
    await learn((each) => each.kind === "site" && each.owner === owner && each.site === site);
    throw new Refused("denied_site", { site });
  }
  if (asked && now !== "granted") return false;
  if (asks.some((ask) => ask.kind === "site" && ask.page && ask.tab === tab && frames.some(({ frameId }) => frameId === ask.frame))) return false;
  const act = asks.find((ask) => ask.kind === "act" && frames.some(({ documentId }) => documentId === ask.document));
  if (act?.answer === "no") {
    await learn(({ request }) => request === act.request);
    throw new Refused("declined");
  }
  if (act && act.answer !== "once") return false;
  await learn((each) => each.owner === owner && each.result === "allowed" && (each.kind === "act" ? frames.some(({ documentId }) => documentId === each.document)
    : each.site === site || (each.tab === tab && frames.some(({ frameId }) => frameId === each.frame))));
  return true;
}
