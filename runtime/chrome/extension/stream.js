// タブの配信。ランタイムから届いた「あるべき姿の全部」（want）に、タブの取得を合わせる。取得と送信そのものは offscreen.js が行う。
//
// 取得するのは、本人が拡張の画面で「配信を許可」を押したタブだけ。Chrome も、本人がそのタブを表示して拡張のアイコンを押すまでは取得させない。
// 許可には、会話（AI）にも映像と音を見せることを含む（sharing.js）。サイトの「読む」「操作」とは別の許可で、映像の秘密は伏せない。取得を始めた後は、別のサイトへ移っても続く。
// 何かが変わるたびに、いつも全部を見て決め直す。何度行っても、途中で Service Worker が止まっても、同じ結果になる。
//
// storage.session に残すもの。Chrome を終えるか、拡張を読み込み直すと、取得と一緒に消える。
//   stream: { pin: この起動の印, wants: { 管理するホスト: { want, until: 次が届かなければやめる時刻 } }, allowed: 本人が許可したタブ, kept: Chrome が自動で破棄しないようにしたタブ }
//   casts: key → { from, tab, status, reason, target, offer }。tab は Chrome での番号。どちらも、画面（webui/chrome/Casts.tsx）も読む。
import { askStream, keepStreams, siteOf } from "./consent.js";
import { matched } from "./operations.js";
import { readVeiled } from "./sharing.js";
import { own } from "./tabs.js";
import { inTurn, sleep } from "./turns.js";

const ALARM = "stream";
const VALID = 120 * 1000; // want が届かなくなってから、やめるまで
const RELEASE = 2000; // 前の取得が終わるのを待つ時間

const identify = () => crypto.randomUUID().replaceAll("-", "");
const load = () => chrome.storage.session.get({ stream: { pin: identify(), wants: {}, allowed: [], kept: [] }, casts: {} });

const set = (cast, status, reason = null, more = {}) => Object.assign(cast, { status, reason, target: null, offer: null, ...more });
// denied と unavailable は、同じ key では二度と始めない。頼み直すと、新しい key で届く。
const ended = ({ status }) => status === "denied" || status === "unavailable";

// change で変えてから、取得を合わせる。
const update = (change = () => {}) => inTurn("stream", async () => {
  const saved = await load();
  await change(saved);
  await settle(saved);
  await chrome.storage.session.set(saved);
});

export const receiveWant = ({ from, want }) => update(({ stream, casts }) => {
  stream.wants[from] = { want, until: Date.now() + VALID };
  for (const [key, cast] of Object.entries(casts)) if (cast.from === from && !want.sources.some((each) => each.key === key)) delete casts[key];
});

// 切断と緊急停止。どの key がどのタブかは残し、つなぎ直して同じ want が届いたら戻す。
export const endStreams = () => update(({ stream }) => (stream.wants = {}));

// 管理するホスト（from）に返す、今の姿の全部
export async function haveOf(from) {
  const [{ stream, casts }, veiled] = await Promise.all([load(), readVeiled()]);
  const sources = stream.wants[from]?.want.sources.filter(({ key }) => casts[key]) ?? [];
  return { sources: sources.map(({ key }) => {
    const { tab, status, reason, target, offer } = casts[key];
    const shareable = !ended(casts[key]) && stream.allowed.includes(tab) && !veiled.includes(tab);
    return { key, pin: stream.pin, status, reason, shareable, target, width: null, height: null, offer, answer: null }; // 大きさは、受け取った合成側が返す。
  }), streams: [] };
}

async function settle({ stream, casts }) {
  const now = Date.now();
  for (const [from, { until }] of Object.entries(stream.wants)) if (until <= now) delete stream.wants[from];
  const next = Math.min(...Object.values(stream.wants).map(({ until }) => until));
  if (next < Infinity) chrome.alarms.create(ALARM, { when: next });

  const tabs = new Map((await chrome.tabs.query({})).map((tab) => [tab.id, tab]));
  stream.allowed = stream.allowed.filter((id) => tabs.has(id));
  const wanted = Object.entries(stream.wants).flatMap(([from, { want }]) => want.sources.map((source) => ({ ...source, from })));
  for (const source of wanted) {
    source.cast = casts[source.key] ??= await bind(source);
    source.tab = source.cast.tab;
    if (!ended(source.cast) && !tabs.has(source.tab)) set(source.cast, "unavailable", "gone");
  }
  for (const [key, cast] of Object.entries(casts)) if (!ended(cast) && !wanted.some((each) => each.key === key)) set(cast, "idle"); // want がまた届くまで

  const live = () => wanted.filter(({ tab, cast }) => !ended(cast) && stream.allowed.includes(tab));
  const { tabs: captured } = await follow(live()); // 要らなくなった分は、許可を尋ねたり取得したりする前にやめる。
  for (const source of wanted) {
    if (ended(source.cast) || (captured.includes(source.tab) && stream.allowed.includes(source.tab))) continue;
    const sharing = wanted.filter(({ tab, cast }) => tab === source.tab && !ended(cast));
    if (await start(source, tabs.get(source.tab), sharing, stream)) captured.push(source.tab);
  }
  const { links } = await follow(live());
  for (const { key, cast } of live()) {
    const { offer = null, lost = false } = links[key] ?? {};
    if (lost) set(cast, "disconnected", "media", { offer });
    else set(cast, offer ? "running" : "starting", null, { offer });
  }
  const kept = [...new Set(live().map(({ tab }) => tab))];
  const keep = (ids, on) => ids.forEach((id) => chrome.tabs.update(id, { autoDiscardable: !on }).catch(() => {})); // 閉じたタブなら、何もしなくてよい。
  keep(stream.kept.filter((id) => !kept.includes(id)), false);
  keep(kept.filter((id) => !stream.kept.includes(id)), true);
  stream.kept = kept;
  await keepStreams(wanted.map(({ key }) => key), wanted.filter(({ cast }) => cast.status === "waiting").map(({ key }) => key));
}

// 初めて見る key を、今のタブに結び付ける。印（pin）があるのに知らなければ、前の起動で結び付けたもの。番号が別のタブを指すことがあるので使わない。
async function bind({ from, pin, owner, number }) {
  const cast = set({ from, tab: null }, "starting");
  if (pin) return set(cast, "unavailable", "gone");
  const tab = await own(owner, number).catch(() => null);
  return tab ? { ...cast, tab: tab.id } : set(cast, "unavailable", "missing");
}

// まだ取得していないタブの取得を始める。本人の許可がなければ、尋ねる。始めたら真を返す。
async function start({ key, owner, who, number, cast }, tab, sharing, stream) {
  const site = siteOf(tab.url || tab.pendingUrl || "");
  const refuse = (...why) => void set(cast, ...why);
  if (!site) return refuse("unavailable", "restricted");
  const most = (name) => Math.max(...sharing.map(({ video }) => video[name]));
  const begin = () => capture(tab.id, { width: most("width"), height: most("height"), fps: most("fps") });
  if (stream.allowed.includes(tab.id)) {
    const failure = await begin();
    if (failure !== "uninvoked") return !failure || refuse("unavailable", failure);
    stream.allowed = stream.allowed.filter((id) => id !== tab.id); // 別のサイトへ移ったので、もう一度アイコンを押すよう Chrome が求めている。
  }
  if (!(await matched())) return refuse("unavailable", "outdated"); // 前の版の画面は、この確認を出せない。
  const answer = await askStream({ request: key, owner, who, tab: number, place: tab.id, site }, cast.status === "waiting");
  if (answer === "gone") return refuse("unavailable", "missing");
  if (answer === "no") return refuse("denied", "declined");
  if (!answer) return refuse("waiting", "permission", { target: site });
  stream.allowed.push(tab.id);
  const failure = await begin();
  return !failure || refuse("unavailable", failure === "uninvoked" ? "restricted" : failure); // アイコンを押した直後でも始められないページ
}

// --- offscreen.js とのやり取り ---

const PAGE = "offscreen.html";
const has = () => chrome.offscreen.hasDocument();

// 送るもの（live）の全部を渡して、今の様子を聞く。1 つもなければ、Offscreen Document ごと閉じる。
async function follow(live) {
  if (!live.length && (await has())) await chrome.offscreen.closeDocument();
  if (!(await has())) return { tabs: [], links: {} };
  return chrome.runtime.sendMessage({ follow: live.map(({ key, tab, video, answer, ice }) => ({ key, tab, video, answer, ice })) });
}

// 始められなければ理由を返す。uninvoked は、本人がこのサイトでアイコンを押していないこと。
async function capture(tab, video) {
  if (!(await has())) await chrome.offscreen.createDocument({ url: PAGE, reasons: ["USER_MEDIA", "WEB_RTC"], justification: chrome.i18n.getMessage("cast_reason") });
  const due = Date.now() + RELEASE;
  for (;;) {
    try {
      const id = await chrome.tabCapture.getMediaStreamId({ targetTabId: tab });
      const { error } = await chrome.runtime.sendMessage({ capture: { tab, id, video } });
      if (error) return "failed";
      return "";
    } catch ({ message }) {
      if (/not been invoked/.test(message)) return "uninvoked";
      if (!/active stream/.test(message)) return "failed";
      if (Date.now() > due) return "busy"; // 自分の前の取得は、止めてもすぐには終わらない。それでも続くなら、ほかの拡張が取得している。
    }
    await sleep(200);
  }
}

// --- きっかけ ---

export const syncStreams = () => update();

chrome.tabs.onRemoved.addListener(syncStreams);
chrome.alarms.onAlarm.addListener(({ name }) => name === ALARM && syncStreams());
chrome.storage.session.onChanged.addListener(({ asks }) => asks && syncStreams());

// { streams: "changed" } は offscreen.js から、{ uncast: タブ } は画面で本人が「止める」を押したとき。
chrome.runtime.onMessage.addListener(({ streams, uncast }, { url }) => {
  if (streams) syncStreams();
  if (!uncast || url !== chrome.runtime.getURL("popup.html")) return;
  update(({ stream, casts }) => {
    stream.allowed = stream.allowed.filter((id) => id !== uncast);
    for (const cast of Object.values(casts)) if (cast.tab === uncast && !ended(cast)) set(cast, "denied", "stopped_by_user");
  });
});
