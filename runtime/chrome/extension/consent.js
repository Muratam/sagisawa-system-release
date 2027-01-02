// ユーザーの許可。サイトごとの段階と、一覧などの取得（全タブ一覧・閲覧履歴・未割当のタブ）の扱いと、重要操作などの 1 回だけの許可。決められるのは、管理用の接続（manage.js）からと、今のタブのサイトの段階と配信は拡張の画面からで、会話の操作では変えられない。
//
// storage.local の sites は { サイト: "deny"・"read"・"operate" }、newcomer は決めていないサイトの扱い（"ask"・"read"・"operate"）。
// lookups は、全タブ一覧（tabs）・閲覧履歴（history）・未割当のタブ（attach）の取得の扱い（"deny"・"ask"・"always"）。決めていなければ LOOKUPS の初めの値。閲覧履歴には Chrome の任意権限も要る。
// Chrome 自体のサイトの権限（optional_host_permissions）も、ユーザーが許可したときにそのサイトだけ求める。両方がそろって初めて使える。
// storage.session の asks は、ユーザーに尋ねていること。ユーザーに見せる形と、答えの受け付けは review.js にある。
// 埋め込みの枠のことなら、枠の番号（frame）と、外側のページ（page: { title, sites: 外から順のサイト }）も付く。
//   サイト: { id, kind: "site", owner, tab, place, who, site, needs }。許可がそろうか断られると消える。place は Chrome でのタブの番号で、閉じたら消す。重要操作は、ページが移っても消す。
//   重要操作: { id, kind: "act", owner, tab, place, who, site, document, print, important, answer: null・"once"・"no", until }。important.files があれば、ファイルを渡すこと。
//     important.lookup（"tabs"・"browsing"・"visits"・"attach"）があれば、一覧などの取得で、ページには結び付かない（tab・document・site がない）。place があるのは attach だけで、取得するタブ。
//   配信: { id, kind: "stream", owner, tab, place, who, site, answer: null・"no" }。タブの取得のために、アイコンを押してもらうこと（stream.js）。押されて取得が始まるか、断られると消える。
//   配信のために尋ねたものには、サイトの分も含めて stream が付く。request はソースの key。出すのも消すのも stream.js が決める。
// どれも、答えを依頼した会話に届けられるなら、ランタイムが付けた番号（request）が付く。サイトの chosen は、ユーザーがその確認で選んだこと。Chrome の権限がそろうまで、答えたことにはしない。
// storage.session の answers は、request のある依頼へのユーザーの答え（{ id, request, owner, kind, tab, frame, site, needs, document, print, result: "allowed"・"denied" }）。会話が操作の応答で結果を知ると消える。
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

// いつも読み直して変える。change は残す配列を返す。ユーザーが答えた依頼は、change に渡す tell で答えを残す。
export const changeAsks = (change) => inTurn("asks", async () => {
  let answers = await loadAnswers();
  const tell = ({ id, request, owner, kind, tab, frame, site, needs, document, print, stream }, result) => {
    if (request) answers = [...answers.filter((each) => each.request !== request), { id, request, owner, kind, tab, frame, site, needs, document, print, stream, result }].slice(-KEEP);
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

// ユーザーが書いたサイト（URL でもよい）の、siteOf での名前。サイトでなければ空
export const siteNamed = (text) => siteOf(text) || siteOf(addressOf(text));

// このサイトの、Chrome の権限があるか。
export const permitted = (address) => chrome.permissions.contains({ origins: originsOf(address).slice(0, 1) });

async function levelOf(address) {
  const { sites, newcomer } = await chrome.storage.local.get({ sites: {}, newcomer: "ask" });
  return sites[siteOf(address)] ?? newcomer;
}

// 今の許可。"granted"・"denied"・""（まだ）。ユーザーの段階と Chrome の権限の両方を見る。
async function standing(address, needs) {
  const level = await levelOf(address);
  if (level === "deny") return "denied";
  return RANK[level] >= RANK[needs] && (await permitted(address)) ? "granted" : "";
}

// ユーザーは許可したのに、Chrome の権限がないか。
export const ungranted = async (address, needs) => RANK[await levelOf(address)] >= RANK[needs] && !(await permitted(address));

// 尋ねずに確かめる。
export const granted = async (address, needs) => siteOf(address) !== "" && (await standing(address, needs)) === "granted";

// ユーザーが「断る」にしたサイトか。
export const refused = async (address) => (await chrome.storage.local.get({ sites: {} })).sites[siteOf(address)] === "deny";

// level が needs までを許すか、断るか。つまり、needs を尋ねていることへの答えになるか。
export const settles = (level, needs) => level === "deny" || RANK[level] >= RANK[needs];

// needs は "read" か "operate"。許可がなければ、尋ねて断る。
export async function allow(address, needs, from) {
  const site = siteOf(address);
  if (!site) throw new Refused("closed");
  const now = await standing(address, needs);
  if (now) await learn((each) => each.kind === "site" && each.owner === from.owner && each.site === site && (now === "denied" || RANK[needs] >= RANK[each.needs]));
  if (now === "granted") return;
  if (now === "denied") throw new Refused("denied", { site });
  let request;
  await changeAsks((asks) => {
    const old = asks.find((ask) => ask.kind === "site" && !ask.stream && ask.owner === from.owner && ask.site === site); // 配信の分は、先に済んで消えることがあるので、まとめない。
    request = old?.request ?? from.request;
    return [...asks.filter((ask) => ask !== old), { id: old?.id ?? identify(), kind: "site", ...from, request, chosen: old?.chosen, site, needs: old?.needs === "operate" ? "operate" : needs }];
  });
  throw new Refused("permission", { site, needs, request_id: request, ...(from.page && { inside: from.page.sites }) });
}

// 一覧などの取得の、今の扱い（choice）と、要る Chrome の権限があるか（granted）
export const LOOKUPS = { tabs: "tabs", browsing: "history", visits: "history", attach: "attach" }; // 操作の名前ごとの、許可の単位
const USUAL = { tabs: "deny", history: "deny", attach: "ask" }; // 許可の単位ごとの、初めの値
const NEEDED = { tabs: ["tabs"], history: ["history"], attach: [] }; // 要る Chrome の権限
export async function readLookups() {
  const { lookups } = await chrome.storage.local.get({ lookups: {} });
  return Object.fromEntries(await Promise.all(Object.entries(USUAL).map(async ([name, usual]) => [name, { choice: lookups[name] ?? usual, granted: await chrome.permissions.contains({ permissions: NEEDED[name] }) }])));
}

// 一覧などを、1 回取得してよいか。毎回確認なら、同じ条件の許可を 1 つ使う。なければ、尋ねて断る。
// exact は、読む範囲を決める値の全部。conditions は、それをユーザーに見せる形（[文言の名前, 値] の一覧）にしたもので、断りにも入れる。shown は、ユーザーにだけ見せる項目を同じ形で返す。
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

// タブが閉じたか、担当が変わったか、ページか枠（frame）が別の文書（document）に移ったときに、もう答えても効かない分を消す。配信のための分は、担当が変わっても続くので、stream.js に任せる。
export async function forget(place, document = null, frame = 0) {
  const gone = (ask) => ask.place === place && !ask.stream && (!document || (ask.kind === "act" && !ask.important.lookup && ask.document !== document && (!frame || ask.frame === frame)));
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
    // 1 つのタブで尋ねるのは、最後の 1 つだけ。一覧などの取得は、条件ごとに尋ねる。
    known = (each) => each.kind === "act" && each.owner === from.owner && each.tab === from.tab && (from.tab !== undefined || each.print === important.print);
    return [...asks.filter((ask) => !known(ask)), { id: identify(), kind: "act", ...from, site: address ? siteOf(address) : undefined, document, print: important.print, important, answer: null }];
  });
  await learn(known);
  if (answer === "once") return important.print;
  const { name, final } = important;
  const action = { name, final };
  throw answer === "no" ? new Refused("declined", { action }) : new Refused("confirm", { action, ...(address && { site: siteOf(address) }), request_id: request });
}

// 配信のために尋ねる。kind は "site"（サイトの読取）か "stream"（アイコンを押すこと）。もう尋ねていれば、何もしない。サイトの分も、ほかの依頼とまとめずにソースごとに尋ねる。まとめると、まとめた相手が消えたときに、答えを届けられない。
export async function askStream(kind, from) {
  const same = (ask) => ask.kind === kind && ask.site === from.site && ask.request === from.request;
  const over = (ask) => ask.request === from.request || (kind === "site" && !ask.request && ask.owner === from.owner && ask.site === from.site && ask.needs === "read"); // 2 つ目は、停止の前から残っていて、答えを届けられないもの
  if ((await loadAsks()).some(same)) return;
  await learn(({ request }) => request === from.request); // 前の答えが残っていると、ランタイムがそれを今の答えと取り違える。
  await changeAsks((asks) => [...asks.filter((ask) => !over(ask)), { id: identify(), kind, ...from, stream: true, ...(kind === "site" ? { needs: "read" } : { answer: null }) }]);
}

// アイコンを押すのを、ユーザーが断ったか。
export const pressRefused = async (key) => (await loadAsks()).some(({ kind, request, answer }) => kind === "stream" && request === key && answer === "no");

// アイコンが押されて、タブ（place）の取得が始まった。
export async function endPress(place) {
  const done = (ask) => ask.kind === "stream" && ask.place === place;
  if (!(await loadAsks()).some(done)) return;
  await changeAsks((asks, tell) => {
    for (const ask of asks) if (done(ask) && !ask.answer) tell(ask, "allowed");
    return asks.filter((ask) => !done(ask));
  });
}

// 待っている（waiting）もののほかの配信の確認と、もう頼まれていない（wanted にない）ものへの答えを消す。どちらも key の一覧。許可か拒否の決まったサイトの分は、settleAsks が答えとして届けてから消す。
export async function keepStreams(wanted, waiting) {
  const over = new Set();
  for (const { id, kind, site, request, stream } of await loadAsks()) if (stream && !waiting.includes(request) && (kind !== "site" || !(await standing(addressOf(site), "read")))) over.add(id);
  if (over.size) await changeAsks((asks) => asks.filter(({ id }) => !over.has(id)));
  await learn((each) => each.stream && !wanted.includes(each.request));
}

// ユーザーが答えた（"once"・"no"）後の ask
export function decided(ask, answer, tell) {
  tell(ask, answer === "once" ? "allowed" : "denied");
  return { ...ask, answer, until: Date.now() + VALID };
}

// 今のページと、その中の枠（frames。ページ自体も含む）について尋ねていることに、ユーザーが答えたか。サイトは、答えではなく実際の許可を見る。Chrome の確認に答えるまで使えないため。
export async function answered({ owner, tab, address, frames }) {
  const asks = (await loadAsks()).filter((ask) => ask.owner === owner);
  const site = siteOf(address);
  const asked = asks.find((ask) => ask.kind === "site" && ask.site === site);
  const now = site && (await standing(address, asked?.needs ?? "read"));
  if (now === "denied") {
    await learn((each) => each.kind === "site" && each.owner === owner && each.site === site);
    throw new Refused("denied", { site });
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
