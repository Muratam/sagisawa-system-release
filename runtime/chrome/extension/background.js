// ランタイムとの接続。Native Messaging Host（native/host.py）が、電文をそのままランタイムに流す。電文の形は connection.py にある。
//
// 本人の選択は storage.local の mode で、書き始めるのは画面（popup.js と webui/chrome/Connection.tsx）だけ。ランタイムからは、切る向き（off）にしか変わらない。
//   on はつなぐ。off はつながない。stopped と released は、緊急停止とその解除をランタイムに伝えるまでの間で、伝えたら off になる。
// 緊急停止はランタイムが覚え、すべてのプロファイルに効く。storage.session の stopped は、最後に聞いた控え。
// 接続の様子は storage.session の state に書き、status.js が読んで画面とアイコンに出す。
import { HOST } from "./host.js";
import { abandon, forget, readLookups, reportAsks, settleAsks } from "./consent.js";
import { endRecords, recheckRecords } from "./network.js";
import { releaseAll } from "./dialogs.js";
import { discard } from "./files.js";
import { answer } from "./operations.js";
import { drawIcon, readStatus } from "./status.js";
import { endStreams, haveOf, receiveWant, syncStreams } from "./stream.js";
import { endViews, recheckViews } from "./viewport.js";

const ALARM = "connect";
let port = null;
let refused = false; // ほかのプロファイルがつながっている。
let failures = 0;
let told = null; // 今の接続で最後に知らせた、本人に尋ねていることと答え。つながるまでは null
const said = new Map(); // 今の接続で配信の want を送ってきた、管理するホスト → 最後に返した have

const show = (state, more = {}) => chrome.storage.session.set({ state: { state, ...more } });

// 本人に尋ねていることか答えが変わっていれば、全部を知らせる。古いランタイムは、番号が 0 の電文を無視する。
const tell = () => reportAsks((asks) => {
  const now = JSON.stringify(asks);
  if (!port || told === null || now === told) return;
  told = now;
  port.postMessage({ id: 0, asks });
});

// 全タブ一覧と閲覧履歴の、今の許可を知らせる。
async function tellLookups() {
  const lookups = await readLookups();
  if (port && told !== null) port.postMessage({ id: 0, lookups });
}

// 配信の今の姿が変わっていれば、全部を返す。
async function tellStreams() {
  await tell(); // 許可を尋ねたことは、許可待ちになったことより先に届ける。
  for (const from of said.keys()) {
    const have = await haveOf(from);
    const now = JSON.stringify(have);
    if (!port || !said.has(from) || said.get(from) === now) continue;
    said.set(from, now);
    port.postMessage({ id: 0, stream: { from, have } });
  }
}

// 本人の選択に、今の接続を合わせる。何度呼んでもよい。
async function follow() {
  const { mode, stops } = await chrome.storage.local.get({ mode: "off", stops: null });
  if (mode === "on") {
    chrome.alarms.create(ALARM, { periodInMinutes: 0.5 }); // つなぎ直す途中で Service Worker が止まっても、また始まるように。
    if (!port) connect(stops);
    return;
  }
  endRecords();
  endViews();
  endStreams();
  releaseAll();
  if (port) {
    port.postMessage(mode === "stopped" ? { stop: true } : { bye: true });
    port.disconnect(); // こちらから切ると、onDisconnect は届かない。
    port = null;
    told = null;
    said.clear();
    discard();
  }
  if (mode === "stopped") abandon();
  failures = 0;
  if (mode === "off") {
    chrome.alarms.clear(ALARM);
    show("off");
  } else {
    await deliver(mode);
  }
}

// 緊急停止は、届くまで繰り返す。解除は繰り返さない。後から届いて、別の緊急停止を解かないように。
async function deliver(mode) {
  const stop = mode === "stopped";
  if (stop) chrome.alarms.create(ALARM, { periodInMinutes: 0.5 });
  const reply = await chrome.runtime.sendNativeMessage(HOST, { stop }).catch(() => null);
  if (reply) await chrome.storage.session.set({ stopped: reply.stopped });
  else if (stop) return show("undelivered");
  const now = await chrome.storage.local.get("mode");
  if (now.mode === mode) await chrome.storage.local.set({ mode: "off" });
}

function connect(stops) {
  const opened = (port = chrome.runtime.connectNative(HOST));
  refused = false;
  if (!failures) show("connecting"); // 繰り返す間は、前の理由を出しておく。
  opened.onMessage.addListener((message) => receive(opened, message));
  opened.onDisconnect.addListener(() => {
    const detail = chrome.runtime.lastError?.message;
    if (port !== opened) return;
    port = null;
    told = null;
    said.clear(); // 配信は続ける。ランタイムが戻らなければ、stream.js の期限でやめる。
    endRecords();
    endViews();
    releaseAll();
    discard();
    show(refused ? "busy" : "connecting", { detail: refused ? "" : detail });
    setTimeout(follow, Math.min(1000 * 2 ** failures++, 16000));
  });
  opened.postMessage({ hello: chrome.runtime.getManifest().version, stops });
}

async function receive(opened, message) {
  if ("id" in message) {
    const live = () => port === opened;
    const reply = await answer(message, live);
    await tell(); // 尋ねたことは、応答より先に届ける。
    if (live()) opened.postMessage({ id: message.id, ...reply });
    return;
  }
  if (message.stream) {
    said.set(message.stream.from, ""); // 同じ want にも、必ず 1 回は返す。
    await receiveWant(message.stream);
    return tellStreams();
  }
  refused = message.refused === "busy";
  if (message.hello) {
    failures = 0;
    show("connected", { host: message.hello });
    told = "";
    tell();
    tellLookups();
  }
  chrome.storage.session.set({ stopped: message.stopped });
  // 緊急停止されたか、気づかないうちに解除まで済んでいたら、本人がまた「接続」を押すまでつながない。
  if (message.refused === "stopped") {
    endStreams(); // 確認から番号を外す前に。後だと、待っていた配信が、確認が消えたとみて終わる。
    abandon();
  }
  chrome.storage.local.set(message.refused === "stopped" ? { mode: "off" } : { stops: message.stops });
}

chrome.runtime.onInstalled.addListener(follow);
chrome.runtime.onStartup.addListener(follow);
chrome.alarms.onAlarm.addListener(follow);
chrome.storage.local.onChanged.addListener((changes) => changes.mode && follow());
chrome.storage.local.onChanged.addListener((changes) => (changes.sites || changes.newcomer || changes.lookups) && settleAsks());
chrome.permissions.onAdded.addListener(settleAsks);
chrome.storage.local.onChanged.addListener((changes) => changes.lookups && tellLookups());
chrome.permissions.onAdded.addListener(tellLookups);
chrome.permissions.onRemoved.addListener(tellLookups);
chrome.storage.local.onChanged.addListener((changes) => (changes.sites || changes.newcomer) && recheckRecords());
chrome.permissions.onRemoved.addListener(recheckRecords);
chrome.storage.local.onChanged.addListener((changes) => (changes.sites || changes.newcomer) && recheckViews());
chrome.permissions.onRemoved.addListener(recheckViews);
chrome.storage.session.onChanged.addListener((changes) => (changes.asks || changes.answers) && tell());
chrome.storage.session.onChanged.addListener((changes) => (changes.casts || changes.veiled) && tellStreams());
chrome.tabs.onRemoved.addListener((id) => forget(id));
chrome.webNavigation.onCommitted.addListener(({ tabId, frameId, documentId }) => forget(tabId, documentId, frameId));
chrome.storage.local.onChanged.addListener((changes) => changes.mode && drawIcon());
chrome.storage.session.onChanged.addListener((changes) => (changes.state || changes.stopped || changes.asks) && drawIcon());

// アイコンは Chrome が覚えていて、Service Worker が止まっても残るので、始まるたびに描き直す。前の接続が「接続中」のまま残っていれば、つなぎ直して改める。
readStatus().then(({ now }) => (now === "connected" && !port ? follow() : drawIcon()));
syncStreams(); // 止まっている間に変わったことを、取り込む。
