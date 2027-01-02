// ユーザーの画面（Web UI）からの管理のための、ランタイムとの 2 本目の接続。AI の操作の接続（background.js）と違い、停止中も張ったままにする。
//
// ここで受け付けるのは REQUESTS だけで、会話の操作（operations.js の OPERATIONS）は呼べない。操作の接続からも、ここのものは呼べない。電文の形は connection.py にある。
// こちらからランタイムに尋ねるのは、拡張の画面でユーザーが今のタブの担当を選ぶときだけ（ask）。
// storage.session の manage は { host: 接続先の名前, receivers: 担当を選べるか, outdated: ランタイムが古くて管理できないか }。拡張の画面に出す（status.js と webui/chrome/Owner.tsx）。
import { settleAsks, siteNamed } from "./consent.js";
import { give } from "./handover.js";
import { HOST } from "./host.js";
import { readIcon, siteIcons } from "./icons.js";
import { allowLookup, allowNewcomer, missingOf, readPermits } from "./permits.js";
import { changeSite, readAsks, resolve } from "./review.js";
import { readStatus } from "./status.js";
import { readCasts, uncast } from "./stream.js";
import { describe, idOf, nameOf, owners, survey } from "./tabs.js";
import { inTurn, reasonOf, Refused } from "./turns.js";

const ALARM = "manage";
const QUICK = 5; // 1〜16 秒の間隔でつなぎ直す回数。その後は、アラームで 1 分ごと
let port = null;
let told = null; // 今の接続で最後に知らせた state。返事が来るまでは null
let receivers = false; // 今の接続のランタイムが、担当の問い合わせ（ask）に答えるか。
let failures = 0;
let expiry; // 1 回だけの許可の期限が切れたら、知らせ直す。

// このプロファイルの印。Chrome は、プロファイルの名前を拡張に教えない。
export const readProfile = () => inTurn("profile", async () => {
  const saved = await chrome.storage.local.get("profile");
  if (saved.profile) return saved.profile;
  const profile = crypto.getRandomValues(new Uint32Array(1))[0].toString(16).padStart(8, "0");
  await chrome.storage.local.set({ profile });
  return profile;
});

// --- タブの一覧 ---

async function listTabs() {
  const found = await survey();
  const icons = new Map(); // favIconUrl → 読んでいるアイコン。同じものは 1 回だけ読む。
  const iconOf = ({ url, favIconUrl }) => {
    if (!favIconUrl) return null; // 聞くと、Chrome の既定の絵が返る。
    if (!icons.has(favIconUrl)) icons.set(favIconUrl, readIcon(url));
    return icons.get(favIconUrl);
  };
  return { tabs: await Promise.all(found.map(async ({ id, windowId, index, active, pinned, audible, holder, ...tab }) => {
    const { title, url } = describe(tab);
    return { tab: await nameOf(id), title, url, window: windowId, index, active, pinned, audible: audible ?? false, holder, icon: await iconOf(tab) };
  })) };
}

// --- 今の姿 ---

// 中身が変わるたびに増える数。画面は、これを見て読み直す。
const marks = {};
function markOf(name, found) {
  const now = JSON.stringify(found);
  if (marks[name]?.now !== now) marks[name] = { now, count: (marks[name]?.count ?? 0) + 1 };
  return marks[name].count;
}

async function readState() {
  const [{ now, detail }, asks, casts, permits, held] = await Promise.all([readStatus(), readAsks(), readCasts(), readPermits(), owners()]);
  return {
    mode: now, detail, asks, casts: await Promise.all(casts.map(async ({ id, ...cast }) => ({ tab: await nameOf(id), ...cast }))),
    missing: missingOf(permits), marks: { permissions: markOf("permissions", permits), tabs: markOf("tabs", held) },
  };
}

// 変わっていれば、全部を知らせる。
const tell = () => inTurn("manage", async () => {
  if (told === null) return;
  const state = await readState();
  const now = JSON.stringify(state);
  if (told === null || now === told) return;
  told = now;
  port.postMessage({ id: 0, state });
  clearTimeout(expiry);
  const next = Math.min(...state.asks.map(({ until }) => until ?? Infinity));
  if (next < Infinity) expiry = setTimeout(tell, next - Date.now() + 100);
});

// --- 要求 ---

const permissions = () => readPermits();

const REQUESTS = {
  async connect() {
    await chrome.storage.local.set({ mode: "on" });
    return {};
  },
  async disconnect() {
    await chrome.storage.local.set({ mode: "off" });
    return {};
  },
  async answer({ id, revision, answer }) {
    await resolve(id, revision, answer);
    return {};
  },
  permissions,
  // 許可の一覧（permissions）を待たせないように、別に読む。
  async icons() {
    const [{ sites }, open] = await Promise.all([readPermits(), chrome.tabs.query({})]);
    return { sites: await siteIcons(sites.map(({ site }) => site), open) };
  },
  async set_site({ site, level }) {
    const name = siteNamed(site);
    if (!name) throw new Refused("failed");
    await changeSite(name, level);
    return permissions();
  },
  async set_newcomer({ level }) {
    await allowNewcomer(level);
    await settleAsks();
    return permissions();
  },
  async set_lookup({ name, choice }) {
    await allowLookup(name, choice);
    await settleAsks();
    return permissions();
  },
  tabs: listTabs,
  async assign({ tabs, to }) {
    await give(await Promise.all(tabs.map(idOf)), to);
    return listTabs();
  },
  async uncast({ tab }) {
    await uncast(await idOf(tab));
    return {};
  },
};

async function run({ manage: name, arguments: given }) {
  try {
    if (!Object.hasOwn(REQUESTS, name)) throw new Refused("unknown");
    return { result: await REQUESTS[name](given) };
  } catch (error) {
    const { reason, more } = reasonOf(error);
    return { error: reason, more };
  }
}

// --- 拡張の画面からの、今のタブの担当と、確認への答え ---

const asking = new Map(); // 番号 → 返事を待っている問い合わせ
let asked = 0;

// 渡せる会話と、渡す形は、ランタイムの receivers.py が決める。
const ask = (name, given = {}) => new Promise((resolve, reject) => {
  if (!receivers) throw new Refused("away");
  asking.set(++asked, { resolve, reject });
  port.postMessage({ ask: name, number: asked, arguments: given });
});

const DESK = {
  // holder は画面に出す形の担当。ready が偽なら変えられないので、名前（who）だけを返す。
  async holder({ tab }) {
    const found = (await survey()).find(({ id }) => id === tab);
    const ready = receivers && found !== undefined;
    return { ready, who: found?.holder?.who ?? "", holder: ready && found.holder ? await ask("holder", found.holder) : null };
  },
  receivers: () => ask("receivers"),
  async assign({ tab, to }) {
    await give([tab], await ask("receiver", { to }));
    return DESK.holder({ tab });
  },
  // Web UI からの答え（REQUESTS の answer）と同じものを、同じ順番で受け付ける。ランタイムと切れている間の答えは、つながったときに届く。
  asks: () => readAsks(),
  answer: ({ id, revision, answer }) => resolve(id, revision, answer),
};

chrome.runtime.onMessage.addListener(({ desk, ...given }, { url }, reply) => {
  if (!desk || url !== chrome.runtime.getURL("popup.html")) return;
  DESK[desk](given).then((result) => reply({ result }), (error) => reply({ error: reasonOf(error).reason }));
  return true; // 後から返す。
});

// --- 接続 ---

async function connect() {
  const profile = await readProfile();
  if (port) return;
  const opened = (port = chrome.runtime.connectNative(HOST));
  opened.onMessage.addListener((message) => receive(opened, message));
  opened.onDisconnect.addListener(() => {
    void chrome.runtime.lastError;
    if (port !== opened) return;
    const known = told !== null;
    port = null;
    told = null;
    receivers = false;
    for (const { reject } of asking.values()) reject(new Refused("away"));
    asking.clear();
    clearTimeout(expiry);
    if (known) chrome.storage.session.get("manage").then(({ manage }) => chrome.storage.session.set({ manage: { ...manage, receivers } }));
    if (!known) probe();
    if (failures < QUICK) setTimeout(connect, 1000 * 2 ** failures++);
  });
  opened.postMessage({ manage: 1, version: chrome.runtime.getManifest().version, profile });
}

// 返事なしで切れた。前の版にあった問い合わせには答えるなら、ランタイムは動いていて、この接続を知らない前の版。
async function probe() {
  const reply = await chrome.runtime.sendNativeMessage(HOST, { stop: null }).catch(() => null);
  if (reply && told === null) await chrome.storage.session.set({ manage: { outdated: true } });
}

async function receive(opened, message) {
  if ("answer" in message) {
    const { resolve, reject } = asking.get(message.answer);
    asking.delete(message.answer);
    return "result" in message ? resolve(message.result) : reject(new Refused("failed"));
  }
  if (!("id" in message)) {
    failures = 0;
    told ??= "";
    receivers = message.manage.receivers ?? false;
    await chrome.storage.session.set({ manage: { host: message.manage.name, receivers } });
    return tell();
  }
  const reply = await run(message);
  await tell(); // 変わったことは、応答より先に届ける。
  if (port === opened) opened.postMessage({ id: message.id, ...reply });
}

const WATCHED = /^(mode|sites|newcomer|lookups|state|asks|casts|stream|owner:.*)$/;
chrome.storage.onChanged.addListener((changes) => Object.keys(changes).some((name) => WATCHED.test(name)) && tell());
chrome.permissions.onAdded.addListener(tell);
chrome.permissions.onRemoved.addListener(tell);
chrome.tabs.onUpdated.addListener((_, { title }) => title !== undefined && tell()); // 配信中のタブの題名
chrome.alarms.onAlarm.addListener(({ name }) => name === ALARM && connect());
chrome.alarms.create(ALARM, { periodInMinutes: 1 });
connect();
