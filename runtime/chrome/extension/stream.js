// タブの配信。ランタイムから届いた「あるべき姿の全部」（want）に、タブの取得を合わせる。取得と送信そのものは offscreen.js が行う。
//
// 配信してよいのは、タブの今のページのサイトが「読取」か「操作」のときだけ。配信だけの許可はない。見るのはページ自体のサイトで、撮影（pages.js の screenshot）と同じく、中の枠は見えるまま映る。
// Chrome は、そのタブでユーザーが拡張のアイコンを押すまで取得させない。断られたときだけ、押すよう頼む。拡張の画面が開くと popup.js が知らせるので、待っていた分を試し直す。操作の説明（instruct.js）で開いたときは、まだ取得できないので、待ち続ける。
// 取得を始めるまでは、許可がなければ尋ねる。始めた後に読んでよくないページに移ったら、尋ねずに、取得も接続も続けたまま、そのタブだけを黒い絵と無音に替える（offscreen.js の Capture）。読んでよくなれば、そのまま戻る。「拒否」のサイトでも同じ。終わりにするのは、ユーザーが止めたか、アイコンを押すのを断ったときだけ。
// 何かが変わるたびに、いつも全部を見て決め直す。何度行っても、途中で Service Worker が止まっても、同じ結果になる。同じ文書の中の移動（pushState など）では、サイトは変わらない。
//
// storage.session に残すもの。Chrome を終えるか、拡張を読み込み直すと、取得と一緒に消える。
//   stream: { pin: この起動の印, wants: { 管理するホスト: { want, until: 次が届かなければやめる時刻 } }, kept: 取得しているタブ。Chrome が自動で破棄しないようにしてある }
//   casts: key → { from, tab, status, reason, target, offer, block, shown, revoked, over: 同じ key では二度と始めないか }。tab は Chrome での番号。target は、尋ねている間だけある。ユーザーの画面には readCasts の形で見せる。
//     block: 今のページを配信してはいけない理由（blockOf）。よければ空。取得しているのに空でなければ、黒い絵と無音を送っている。そのときの status は running で、reason に同じ理由が入る。
//     shown: 配信したサイト。revoked: そのどれかが読めなくなった回数。増えると、管理するホストが、もう許可のないサイトの映った履歴を消す（runtime/streaming/manager.py の _record）。
import { addressOf, askStream, endPress, granted, keepStreams, pressRefused, refused, siteOf } from "./consent.js";
import { own } from "./tabs.js";
import { inTurn, sleep } from "./turns.js";

const ALARM = "stream";
const VALID = 120 * 1000; // want が届かなくなってから、やめるまで
const RELEASE = 2000; // 前の取得が終わるのを待つ時間
const LINGER = 1000; // ページが描き始めてから、前のページの絵が画面から消えるまで。Chrome は、新しいページが描けるまで前の絵を出しておく。

// AI の操作した所。want で頼まれている（pointer）間だけ、ここに覚えて have に載せる。Service Worker が止まると忘れる。
const KEEP = 16; // ソースごとに残す数
const FLOWING = ["move", "drag_move", "input"]; // 続く間は、最新の 1 つにまとめる。
let traced = new Map(); // key → { tab, marks: 古い順の { at, action, x, y } }

const identify = () => crypto.randomUUID().replaceAll("-", "");
const load = () => chrome.storage.session.get({ stream: { pin: identify(), wants: {}, kept: [] }, casts: {} });

const set = (cast, status, reason = null, more = {}) => Object.assign(cast, { status, reason, target: null, offer: null, over: false, ...more });
const end = (cast, status, reason) => set(cast, status, reason, { over: true }); // 頼み直すと、新しい key で届く。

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

// 停止。どの key がどのタブかは残し、つなぎ直して同じ want が届いたら戻す。
export const endStreams = () => update(({ stream }) => (stream.wants = {}));

// 管理するホスト（from）に返す、今の姿の全部
export async function haveOf(from) {
  const { stream, casts } = await load();
  const sources = stream.wants[from]?.want.sources.filter(({ key }) => casts[key]) ?? [];
  return { sources: sources.map(({ key }) => {
    const { tab, status, reason, target, offer, over, revoked } = casts[key];
    const shareable = !over && stream.kept.includes(tab); // 読んでよくないページは黒い絵と無音になっているので、会話に見せてよい。
    return { key, pin: stream.pin, status, reason, shareable, revoked, target, width: null, height: null, offer, answer: null, pointer: traced.get(key)?.marks ?? [] }; // 大きさは、受け取った合成側が返す。
  }), streams: [] };
}

// タブで AI が操作した。頼まれていれば覚える。返すのは、すぐ知らせる（now）か、まとめて知らせる（soon）か。頼まれていなければ undefined
export function trace(tab, { action, x, y }) {
  const flowing = FLOWING.includes(action);
  const found = [...traced.values()].filter((each) => each.tab === tab);
  for (const each of found) {
    const last = each.marks.at(-1);
    const at = Math.max(Date.now(), (last?.at ?? 0) + 1); // 受ける側は、時刻が増えたことで新しい分を見分ける。
    each.marks = [...(flowing && last?.action === action ? each.marks.slice(0, -1) : each.marks), { at, action, x, y }].slice(-KEEP);
  }
  return found.length ? (flowing ? "soon" : "now") : undefined;
}

// 取得しているタブ。同じタブを複数のホストへ送っていても 1 つにまとめる。block は、黒い絵と無音にしている理由。seen_at は、AI が最後に見た時刻
export async function readCasts() {
  const { stream, casts } = await load();
  const sources = Object.values(stream.wants).flatMap(({ want }) => want.sources);
  const found = stream.kept.map(async (id) => {
    const tab = await chrome.tabs.get(id).catch(() => null);
    return tab && { id, title: maskText(tab.title ?? ""), block: Object.values(casts).find((cast) => cast.tab === id && !cast.over && cast.status !== "idle")?.block ?? "", seen_at: sources.filter(({ key }) => casts[key]?.tab === id).map(({ seen_at }) => seen_at ?? "").sort().at(-1) || null };
  });
  return (await Promise.all(found)).filter(Boolean);
}

// ユーザーが配信を止めた。サイトの許可は変えない。
export const uncast = (tab) => update(({ casts }) => {
  for (const cast of Object.values(casts)) if (cast.tab === tab && !cast.over) end(cast, "denied", "stopped_by_user");
});

async function settle({ stream, casts }) {
  const now = Date.now();
  for (const [from, { until }] of Object.entries(stream.wants)) if (until <= now) delete stream.wants[from];
  const next = Math.min(...Object.values(stream.wants).map(({ until }) => until));
  if (next < Infinity) chrome.alarms.create(ALARM, { when: next });

  const tabs = new Map((await chrome.tabs.query({})).map((tab) => [tab.id, tab]));
  const wanted = Object.entries(stream.wants).flatMap(([from, { want }]) => want.sources.map((source) => ({ ...source, from })));
  for (const source of wanted) {
    source.cast = casts[source.key] ??= await bind(source);
    source.tab = source.cast.tab;
    if (source.cast.over) continue;
    if (!tabs.has(source.tab)) end(source.cast, "unavailable", "gone");
    else if (await pressRefused(source.key)) end(source.cast, "denied", "declined");
    else await judge(source.cast, tabs.get(source.tab));
  }
  for (const [key, cast] of Object.entries(casts)) if (!cast.over && !wanted.some((each) => each.key === key)) set(cast, "idle"); // want がまた届くまで

  const live = () => wanted.filter(({ cast }) => !cast.over);
  const { tabs: captured } = await follow(live()); // 要らなくなった分は、新しく取得する前にやめる。
  for (const source of live()) {
    if (captured.includes(source.tab)) continue;
    const sharing = live().filter(({ tab }) => tab === source.tab);
    if (await start(source, tabs.get(source.tab), sharing)) captured.push(source.tab);
  }
  const { tabs: kept, links } = await follow(live());
  for (const { key, tab, cast } of live().filter(({ tab }) => captured.includes(tab))) {
    const { offer = null, lost = false } = links[key] ?? {};
    if (lost) set(cast, "disconnected", "media", { offer });
    else set(cast, offer ? "running" : "starting", (offer && cast.block) || null, { offer });
  }
  traced = new Map(live().filter(({ pointer, cast }) => pointer && !cast.block).map(({ key, tab }) => [key, { tab, marks: traced.get(key)?.marks ?? [] }]));
  const keep = (ids, on) => ids.forEach((id) => chrome.tabs.update(id, { autoDiscardable: !on }).catch(() => {})); // 閉じたタブなら、何もしなくてよい。
  keep(stream.kept.filter((id) => !kept.includes(id)), false);
  keep(kept.filter((id) => !stream.kept.includes(id)), true);
  stream.kept = kept;
  await keepStreams(wanted.map(({ key }) => key), wanted.filter(({ cast }) => cast.target).map(({ key }) => key));
}

// 初めて見る key を、今のタブに結び付ける。印（pin）があるのに知らなければ、前の起動で結び付けたもの。番号が別のタブを指すことがあるので使わない。
async function bind({ from, pin, owner, number }) {
  const cast = set({ from, tab: null, block: "", shown: [], revoked: 0 }, "starting");
  if (pin) return end(cast, "unavailable", "gone");
  const tab = await own(owner, number).catch(() => null);
  return tab ? { ...cast, tab: tab.id } : end(cast, "unavailable", "missing");
}

// 今のページを配信してはいけない理由。よければ空
async function blockOf(url) {
  if (!siteOf(url)) return "restricted";
  if (await granted(url, "read")) return "";
  return (await refused(url)) ? "declined" : "permission";
}

async function judge(cast, { url = "" }) {
  cast.block = await blockOf(url);
  const readable = await Promise.all(cast.shown.map((site) => granted(addressOf(site), "read")));
  if (readable.includes(false)) cast.revoked++;
  cast.shown = [...new Set([...cast.shown.filter((_, at) => readable[at]), ...(cast.block ? [] : [siteOf(url)])])];
}

// まだ取得していないタブの取得を始める。読取の許可がなければ、尋ねる。始めたら真を返す。
async function start({ key, owner, who, number, tab, cast }, { url = "", pendingUrl }, sharing) {
  const site = siteOf(url);
  if (cast.block === "restricted") return void (pendingUrl ? set(cast, "starting") : set(cast, "unavailable", "restricted")); // 配信できるページに移ったら、始める。
  if (cast.block === "declined") return void set(cast, "waiting", "declined"); // 拒否のサイトでは尋ねない。読んでよいサイトに移るか、許可が変わったら、始める。
  if (cast.block) {
    await askStream("site", { request: key, owner, who, tab: number, place: tab, site });
    return void set(cast, "waiting", "permission", { target: site });
  }
  const most = (name) => Math.max(...sharing.map(({ video }) => video[name]));
  const failure = await capture(tab, { width: most("width"), height: most("height"), fps: most("fps") });
  if (!failure) {
    await endPress(tab);
    return true;
  }
  if (failure !== "uninvoked") return void end(cast, "unavailable", failure);
  await askStream("stream", { request: key, owner, who, tab: number, place: tab, site });
  set(cast, "waiting", "icon", { target: site });
}

// --- 送る前の確かめ（offscreen.js の Capture） ---

const pages = new Map(); // タブ → { documentId, count }。最後に移ったページと、移るたびに 1 つ増える数

const turnPage = (tab, documentId) => pages.set(tab, { documentId, count: (pages.get(tab)?.count ?? Date.now()) + 1 });

// タブの今のページ。移った知らせは少し遅れるので、届くまで待つ。知らせのない移り方なら、間に何があったか分からないので、数を飛ばす。
async function pageOf(tab) {
  for (const due = Date.now() + 200; ; await sleep(1)) {
    const frame = await chrome.webNavigation.getFrame({ tabId: tab, frameId: 0 });
    const last = pages.get(tab);
    if (last?.documentId === frame.documentId) return { ...last, url: frame.url };
    if (!last || Date.now() > due) pages.set(tab, { documentId: frame.documentId, count: Date.now() });
  }
}

// タブの今のページが読んでよいものなら、その { documentId, count }。だめなら null。opening なら、送り始めるところ。前のページの絵が残っていることがあるので、今のページが描かれて、それが消えるまで待つ。
async function inspect({ tab, opening }) {
  const { url, ...page } = await pageOf(tab);
  if (!(await granted(url, "read"))) return null;
  if (!opening) return page;
  let busy = true;
  const draw = { target: { tabId: tab, documentIds: [page.documentId] }, func: () => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))) };
  const drawn = chrome.scripting.executeScript(draw).then(() => sleep(LINGER)).finally(() => (busy = false));
  drawn.catch(() => {}); // 先にやめた後の失敗は、見なくてよい。
  for (; busy; await sleep(50)) if (pages.get(tab)?.count !== page.count) return null; // 次のページへ移った。前のページは「戻る」のために止められ、描き終わらないことがある。
  await drawn;
  const now = await inspect({ tab });
  return now?.count === page.count ? now : null;
}

// --- offscreen.js とのやり取り ---

const PAGE = "offscreen.html";
const has = () => chrome.offscreen.hasDocument();

// 続ける分（live）の全部を渡して、今の様子を聞く。1 つもなければ、Offscreen Document ごと閉じる。
async function follow(live) {
  if (!live.length && (await has())) await chrome.offscreen.closeDocument();
  if (!(await has())) return { tabs: [], links: {} };
  return chrome.runtime.sendMessage({ follow: live.map(({ key, tab, video, answer, ice }) => ({ key, tab, video, answer, ice })) });
}

// 始められなければ理由を返す。uninvoked は、ユーザーがこのサイトでアイコンを押していないこと。
async function capture(tab, video) {
  const due = Date.now() + RELEASE;
  for (;;) {
    try {
      const id = await chrome.tabCapture.getMediaStreamId({ targetTabId: tab });
      if (!(await has())) await chrome.offscreen.createDocument({ url: PAGE, reasons: ["USER_MEDIA", "WEB_RTC"], justification: chrome.i18n.getMessage("cast_reason") });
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
chrome.tabs.onRemoved.addListener((id) => pages.delete(id));
chrome.webNavigation.onCommitted.addListener(({ tabId, frameId, documentId }) => {
  if (frameId) return;
  turnPage(tabId, documentId);
  syncStreams();
});
chrome.alarms.onAlarm.addListener(({ name }) => name === ALARM && syncStreams());
chrome.storage.session.onChanged.addListener(({ asks }) => asks && syncStreams());
chrome.storage.local.onChanged.addListener(({ sites, newcomer }) => (sites || newcomer) && syncStreams());
chrome.permissions.onAdded.addListener(syncStreams);
chrome.permissions.onRemoved.addListener(syncStreams);

// { streams: "changed" } と { inspect } は offscreen.js から、{ opened } は、拡張の画面が開いたとき。
chrome.runtime.onMessage.addListener(({ streams, opened, inspect: asked }, _, reply) => {
  if (streams || opened) syncStreams();
  if (!asked) return;
  inspect(asked).then(reply, () => reply(null)); // タブが閉じたか、拡張が入れないページか、待つ間に移った。
  return true;
});
