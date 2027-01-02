// AI の操作のための、ランタイムとの接続。ユーザーの画面からの管理は、別の接続（manage.js）で受ける。Native Messaging Host（native/host.py）が、電文をそのままランタイムに流す。電文の形は connection.py にある。
//
// ユーザーの選択は storage.local の mode で、"on" ならつなぎ、ほかは停止。このプロファイルだけに効き、Chrome を開き直しても残る。書くのは拡張の画面（popup.js）と、管理用の接続（manage.js）。
// storage.local の stops は、前の版が残した緊急停止の回数。気づかないうちに緊急停止されていれば、ランタイムが stopped と断るので、停止にする。
// 接続の様子は storage.session の state に書き、status.js が読んで画面とアイコンに出す。
import { HOST } from "./host.js";
import { abandon, forget, readLookups, reportAsks, settleAsks } from "./consent.js";
import { endRecords, recheckRecords } from "./network.js";
import { releaseAll } from "./dialogs.js";
import { discard } from "./files.js";
import { endGuides, recheckGuides } from "./guides.js";
import { endInstructions, presentInstruction, recheckInstructions } from "./instruct.js";
import { instructedIn, readInstruction } from "./instruction.js";
import { readProfile } from "./manage.js";
import { answer } from "./operations.js";
import { drawIcon, readStatus } from "./status.js";
import { endStreams, haveOf, receiveWant, syncStreams, trace } from "./stream.js";
import { endViews, recheckViews } from "./viewport.js";

const ALARM = "connect";
const GATHER = 100; // AI のポインターの動きを、まとめて知らせる間隔
let port = null;
let refused = false; // ほかのプロファイルがつながっている。
let failures = 0;
let told = null; // 今の接続で最後に知らせた、ユーザーに尋ねていることと答え。つながるまでは null
const said = new Map(); // 今の接続で配信の want を送ってきた、管理するホスト → 最後に返した have

const show = (state, more = {}) => chrome.storage.session.set({ state: { state, ...more } });

// ユーザーに尋ねていることか答えが変わっていれば、全部を知らせる。古いランタイムは、番号が 0 の電文を無視する。
const tell = () => reportAsks((asks) => {
  const now = JSON.stringify(asks);
  if (!port || told === null || now === told) return;
  told = now;
  port.postMessage({ id: 0, asks });
});

// 一覧などの取得の、今の扱いを知らせる。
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

// AI がページを操作した（pointer.js）。クリックなどはすぐに、続く動きはまとめて知らせる。
let gathering = null;
chrome.runtime.onMessage.addListener(({ acted }, { tab }) => {
  const when = acted && tab && trace(tab.id, acted);
  if (when === "now") tellStreams();
  else if (when) gathering ??= setTimeout(() => ((gathering = null), tellStreams()), GATHER);
});

// ユーザーの選択に、今の接続を合わせる。何度呼んでもよい。
async function follow() {
  const profile = await readProfile();
  const { mode, stops } = await chrome.storage.local.get({ mode: "off", stops: null });
  if (mode === "on") {
    chrome.alarms.create(ALARM, { periodInMinutes: 0.5 }); // つなぎ直す途中で Service Worker が止まっても、また始まるように。
    if (!port) connect(stops, profile);
    return;
  }
  endRecords();
  endViews();
  endGuides();
  endInstructions();
  endStreams();
  releaseAll();
  if (port) {
    port.postMessage({ bye: true });
    port.disconnect(); // こちらから切ると、onDisconnect は届かない。
    port = null;
    told = null;
    said.clear();
    discard();
  }
  abandon(); // endStreams より後に。先だと、待っていた配信が、また尋ねる。
  failures = 0;
  chrome.alarms.clear(ALARM);
  show("off");
  chrome.storage.local.remove("stops");
}

function connect(stops, profile) {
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
    endGuides();
    endInstructions();
    releaseAll();
    discard();
    show(refused ? "busy" : "connecting", { detail: refused ? "" : detail });
    setTimeout(follow, Math.min(1000 * 2 ** failures++, 16000));
  });
  opened.postMessage({ hello: chrome.runtime.getManifest().version, stops, profile });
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
  if (message.refused === "stopped") chrome.storage.local.set({ mode: "off" });
}

chrome.runtime.onInstalled.addListener(follow);
chrome.runtime.onStartup.addListener(follow);
chrome.alarms.onAlarm.addListener(({ name }) => name === ALARM && follow());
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
chrome.storage.local.onChanged.addListener((changes) => (changes.sites || changes.newcomer) && recheckGuides());
chrome.permissions.onRemoved.addListener(recheckGuides);
chrome.storage.local.onChanged.addListener((changes) => (changes.sites || changes.newcomer) && recheckInstructions());
chrome.permissions.onRemoved.addListener(() => recheckInstructions());
chrome.tabs.onRemoved.addListener((tab) => recheckInstructions({ tab, url: "" }));
chrome.webNavigation.onCommitted.addListener(async ({ tabId, frameId, url }) => {
  if (frameId || !(await readInstruction(tabId))) return;
  await recheckInstructions({ tab: tabId, url });
  drawIcon([tabId]); // Chrome は、ページが移るとタブごとのバッジを消す。
});
chrome.storage.session.onChanged.addListener((changes) => (changes.asks || changes.answers) && tell());
chrome.storage.session.onChanged.addListener((changes) => (changes.casts || changes.stream) && tellStreams());
chrome.tabs.onRemoved.addListener((id) => forget(id));
chrome.webNavigation.onCommitted.addListener(({ tabId, frameId, documentId }) => forget(tabId, documentId, frameId));
chrome.storage.local.onChanged.addListener((changes) => changes.mode && drawIcon());
chrome.storage.session.onChanged.addListener((changes) => (changes.state || changes.asks) && drawIcon());
chrome.storage.session.onChanged.addListener((changes) => instructedIn(changes).length && drawIcon(instructedIn(changes)));
chrome.storage.session.onChanged.addListener((changes) => instructedIn(changes).length && presentInstruction());
chrome.tabs.onActivated.addListener(presentInstruction);
chrome.windows.onFocusChanged.addListener(presentInstruction);

// アイコンは Chrome が覚えていて、Service Worker が止まっても残るので、始まるたびに描き直す。前の接続が「接続中」のまま残っていれば、つなぎ直して改める。
readStatus().then(({ now }) => (now === "connected" && !port ? follow() : drawIcon()));
syncStreams(); // 止まっている間に変わったことを、取り込む。
