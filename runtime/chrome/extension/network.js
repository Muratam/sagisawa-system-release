// 通信の記録。会話が record で明示して始め、その間だけ debugger をつないだままにする。Chrome は過去の通信を届け直さないため。
//
// 記録はメモリだけに置く。debugger をつないでいる間、Chrome は Service Worker を止めない。止まれば接続も記録もなくなり、集めていない状態に戻る。
// 溜めるのは「読む」を許可したサイトのページが出した通信だけ。本文とヘッダーは受け取っても残さない。
import "./address.js";
import { granted, siteOf } from "./consent.js";
import { connected } from "./debug.js";
import { own } from "./tabs.js";
import { Refused, within } from "./turns.js";

const KEPT = 1000;
const IDLE = 5 * 60 * 1000; // 最後に network を呼んでから、終えるまで

// Chrome でのタブの番号 → 記録。終えた後も、理由（ended）と集めた分を残す。
//   entries は古い順で、change は最後に変わったときの通し番号（count）。sites は、集めた分のページの { サイト: 代表の URL }
const records = new Map();

const finish = (record, reason) => {
  if (record.ended) return;
  record.ended = reason;
  clearTimeout(record.timer);
  record.stop();
};

const touch = (record) => {
  clearTimeout(record.timer);
  if (!record.ended) record.timer = setTimeout(() => finish(record, "timeout"), IDLE);
};

async function begin(tabId, owner, number, due) {
  const record = { id: crypto.randomUUID().slice(0, 8), owner, number, entries: [], open: new Map(), sites: new Map(), count: 0, made: 0, discarded: 0, ended: null, work: Promise.resolve() };
  const stopped = new Promise((resolve) => (record.stop = resolve));
  // 許可を確かめる間に順番が入れ替わらないように、1 つずつ処理する。
  const listen = ({ tabId: from }, method, found) => {
    if (from === tabId && Object.hasOwn(EVENTS, method)) record.work = record.work.then(() => record.ended || EVENTS[method](record, found));
  };
  const started = new Promise((resolve, reject) => {
    record.closed = connected(tabId, async (send) => {
      chrome.debugger.onEvent.addListener(listen);
      try {
        // alert などが出ていると応答しないので、終わると決まったら待たずに外す。本文は Chrome にも溜めさせない。
        await Promise.race([send("Network.enable", { maxTotalBufferSize: 0, maxResourceBufferSize: 0 }), stopped]);
        resolve();
        await stopped;
        send("Network.disable").catch(() => {});
      } finally {
        chrome.debugger.onEvent.removeListener(listen);
      }
    }).catch(reject);
  });
  records.set(tabId, record);
  try {
    await within(started, due, "stuck");
  } catch (error) {
    finish(record, "failed");
    records.delete(tabId);
    throw error;
  }
  return record;
}

// --- 届いた通信 ---

function change(record, entry, more) {
  Object.assign(entry, more, { change: ++record.count });
}

const EVENTS = {
  async "Network.requestWillBeSent"(record, { requestId, documentURL, request, type, timestamp, wallTime, redirectResponse }) {
    const before = record.open.get(requestId);
    if (before && redirectResponse) change(record, before, { state: "done", status: redirectResponse.status, size: redirectResponse.encodedDataLength, ms: lasted(before, timestamp) });
    record.open.delete(requestId);
    if (request.url.startsWith("data:") || !(await granted(documentURL, "read"))) return;
    record.sites.set(siteOf(documentURL), documentURL);
    const entry = { id: ++record.made, time: new Date(wallTime * 1000).toISOString(), method: request.method, url: maskAddress(request.url), kind: (type ?? "Other").toLowerCase(), state: "pending", status: null, ms: null, size: null, cached: false, error: null, start: timestamp };
    change(record, entry, {});
    record.open.set(requestId, entry);
    record.entries.push(entry);
    if (record.entries.length > KEPT) {
      record.entries.shift();
      record.discarded++;
    }
  },
  "Network.requestServedFromCache"(record, { requestId }) {
    const entry = record.open.get(requestId);
    if (entry) change(record, entry, { cached: true });
  },
  "Network.responseReceived"(record, { requestId, response }) {
    const entry = record.open.get(requestId);
    if (entry) change(record, entry, { status: response.status, cached: entry.cached || Boolean(response.fromDiskCache || response.fromPrefetchCache) });
  },
  "Network.loadingFinished"(record, { requestId, timestamp, encodedDataLength }) {
    const entry = record.open.get(requestId);
    if (entry) change(record, entry, { state: "done", ms: lasted(entry, timestamp), size: encodedDataLength });
    record.open.delete(requestId);
  },
  "Network.loadingFailed"(record, { requestId, timestamp, errorText, blockedReason, corsErrorStatus }) {
    const entry = record.open.get(requestId);
    if (entry) change(record, entry, { state: "failed", ms: lasted(entry, timestamp), error: [errorText, blockedReason, corsErrorStatus?.corsError].filter(Boolean).join(" ") });
    record.open.delete(requestId);
  },
};

const lasted = ({ start }, end) => Math.round((end - start) * 1000);

// --- 終わらせるもの ---

chrome.debugger.onDetach.addListener(({ tabId }, reason) => {
  const record = records.get(tabId);
  if (record) finish(record, reason === "canceled_by_user" ? "canceled" : "closed");
});
chrome.tabs.onRemoved.addListener(drop);
chrome.tabs.onUpdated.addListener(async (tabId, { groupId }) => {
  const record = groupId !== undefined && records.get(tabId);
  if (record && !(await own(record.owner, record.number).catch(() => null))) drop(tabId); // グループの外に出た。
});

export function drop(tabId) {
  const record = records.get(tabId);
  if (record) finish(record, "closed");
  records.delete(tabId);
}

// 切断と緊急停止
export const endRecords = () => records.forEach((record) => finish(record, "disconnected"));

// 集めた分のサイトの許可が取り消されていたら、終えて捨てる。
async function recheck(record) {
  for (const address of [...record.sites.values()]) {
    if (await granted(address, "read")) continue;
    finish(record, "revoked");
    Object.assign(record, { ended: "revoked", entries: [], sites: new Map() });
    return;
  }
}
export const recheckRecords = () => Promise.all([...records.values()].map(recheck));

// --- 操作 ---

// 許可のないサイトに移った後でも、終わらせられるようにする。
export async function endRecord(tabId) {
  const record = records.get(tabId);
  if (!record) return;
  finish(record, "asked");
  await record.closed;
}

export async function networkOf(tabId, owner, given, turn) {
  let record = records.get(tabId);
  if (given.record && (!record || record.ended)) record = await begin(tabId, owner, given.tab, turn.due);
  if (!record) throw new Refused("unrecorded");
  touch(record);
  await record.work;
  await recheck(record);
  const [id, count] = given.since?.split("@") ?? [];
  const after = id === record.id ? Number(count) || 0 : 0;
  const { contains, kind, limit = 100 } = given;
  const found = record.entries
    .filter((entry) => entry.change > after && (!kind || entry.kind === kind) && (!contains || entry.url.toLowerCase().includes(contains.toLowerCase())))
    .sort((a, b) => a.change - b.change);
  const entries = found.slice(0, limit);
  const more = found.length > limit;
  return {
    recording: !record.ended, ended: record.ended,
    entries: entries.map(({ start, change, ...entry }) => entry),
    revision: `${record.id}@${more ? entries.at(-1).change : record.count}`, more, discarded: record.discarded,
  };
}
