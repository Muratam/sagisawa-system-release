// 本人の画面（Web UI）からの管理のための、ランタイムとの 2 本目の接続。AI の操作の接続（background.js）と違い、停止中も張ったままにする。
//
// ここで受け付けるのは REQUESTS だけで、会話の操作（operations.js の OPERATIONS）は呼べない。操作の接続からも、ここのものは呼べない。電文の形は connection.py にある。
// storage.session の manage は { host: 接続先の名前, outdated: ランタイムが古くて管理できないか }。拡張の画面に出す（status.js）。
import { settleAsks, siteNamed } from "./consent.js";
import { give } from "./handover.js";
import { HOST } from "./host.js";
import { allowLookup, allowNewcomer, missingOf, readPermits } from "./permits.js";
import { changeSite, readAsks, resolve } from "./review.js";
import { readStatus } from "./status.js";
import { readCasts, uncast } from "./stream.js";
import { describe, owners, survey } from "./tabs.js";
import { inTurn, reasonOf, Refused } from "./turns.js";

const ALARM = "manage";
const QUICK = 5; // 1〜16 秒の間隔でつなぎ直す回数。その後は、アラームで 1 分ごと
let port = null;
let told = null; // 今の接続で最後に知らせた state。返事が来るまでは null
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

// --- タブの番号 ---

// 本人の画面に渡すタブの番号には、この起動の印を付ける。Chrome を開き直すと、Chrome での番号は別のタブを指す。
const pin = chrome.storage.session.get("pin").then(async (saved) => {
  const mark = saved.pin ?? crypto.randomUUID().slice(0, 4);
  await chrome.storage.session.set({ pin: mark });
  return mark;
});
const nameOf = async (id) => `${await pin}-${id}`;

async function idOf(name) {
  const [mark, id] = name.split("-");
  const tab = mark === (await pin) && (await chrome.tabs.get(Number(id)).catch(() => null));
  if (!tab) throw new Refused("gone");
  return tab.id;
}

async function listTabs() {
  const found = await survey();
  return { tabs: await Promise.all(found.map(async ({ id, windowId, index, active, pinned, audible, holder, ...tab }) => {
    const { title, url } = describe(tab);
    return { tab: await nameOf(id), title, url, window: windowId, index, active, pinned, audible: audible ?? false, holder };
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
    mode: now, detail, asks, casts: await Promise.all(casts.map(async ({ id, title, seen_at }) => ({ tab: await nameOf(id), title, seen_at }))),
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
    clearTimeout(expiry);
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
  if (!("id" in message)) {
    failures = 0;
    told ??= "";
    await chrome.storage.session.set({ manage: { host: message.manage.name } });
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
