// chrome.debugger。Content Script ではできない、本物の入力・撮影・表示サイズの変更と、ログ・通信の読み取りにだけ使う。使う間だけつなぎ、下の命令のほかは送らない。
// つなぐと、Chrome が「デバッグしています」の帯を全部の窓に出す。
//
// 同じタブには 1 つしかつなげないので、使う物が重なったら同じ接続を分け合い、最後の物が使い終えたら外す。
import { refuseStopped, untilDialog } from "./dialogs.js";
import { HOLD, Refused, sleep, STEP, within } from "./turns.js";

const COMMANDS = new Set([
  "Emulation.setFocusEmulationEnabled", "Input.dispatchMouseEvent", "Input.dispatchKeyEvent", "Input.setInterceptDrags", "Input.dispatchDragEvent", "Page.captureScreenshot", "Page.enable", "Page.handleJavaScriptDialog", "Page.printToPDF",
  "Emulation.setDeviceMetricsOverride", "Emulation.clearDeviceMetricsOverride", "Emulation.setTouchEmulationEnabled",
  "Runtime.enable", "Runtime.disable", "Runtime.getProperties", "Log.enable", "Log.disable", "Network.enable", "Network.disable",
]);

const links = new Map(); // Chrome でのタブの番号 → { users: 使っている数, drawing: 描かせている数, ready: つなぎ終わるまで }

chrome.debugger.onDetach.addListener(({ tabId }) => links.delete(tabId)); // ユーザーが帯の「キャンセル」で外したか、タブが閉じた。

// Service Worker が途中で落ちると、つないだまま残り、帯も消えない。起動したときに外す。ほかの拡張などがつないだものは外れない。
const swept = chrome.debugger.getTargets().then((targets) => Promise.all(targets.filter(({ attached, tabId }) => attached && tabId).map(({ tabId }) => chrome.debugger.detach({ tabId }).catch(() => {}))));

// つなぐ。ダイアログ（dialogs.js）は、出る前に Page を有効にしていないと届かない。止まったページでは応答しないので待たない。
async function attach(target) {
  await swept;
  await chrome.debugger.attach(target, "1.3");
  chrome.debugger.sendCommand(target, "Page.enable").catch(() => {});
}

export const linked = (tabId) => links.has(tabId);

// つないで work を行う。
export async function connected(tabId, work) {
  const target = { tabId };
  const send = (method, parameters) => {
    if (!COMMANDS.has(method)) throw new Error(method);
    return chrome.debugger.sendCommand(target, method, parameters);
  };
  if (!links.has(tabId)) links.set(tabId, { users: 0, drawing: 0, ready: attach(target) });
  const link = links.get(tabId);
  link.users++;
  try {
    await link.ready;
    return await work(send, link);
  } finally {
    link.users--;
    if (!link.users && links.get(tabId) === link) {
      links.delete(tabId);
      await chrome.debugger.detach(target).catch(() => {});
    }
  }
}

// 裏のタブでも、前に出ているときと同じように描かせながら work を行う。ユーザーが見ているタブは変わらない。
// work の中でもう一度呼んでもよく、最後のものが終わるまで続ける。ダイアログで止まったページは描かせる命令に応答しないので、もう描かせていれば送らず、
// 送ったら patience まで待って断る。待つ間にダイアログが出たら、すぐに断る。null なら待ち続ける。
export const attached = (tabId, work, patience = 10000) => connected(tabId, async (send, link) => {
  const first = !link.drawing++;
  try {
    if (first) {
      const drawn = send("Emulation.setFocusEmulationEnabled", { enabled: true });
      if (patience === null) await drawn;
      else if ((await untilDialog(tabId, within(drawn, Date.now() + patience, "stuck"))).dialog) refuseStopped(tabId);
    }
    return await work(send);
  } finally {
    if (!--link.drawing) send("Emulation.setFocusEmulationEnabled", { enabled: false }).catch(() => {}); // alert などが出ていると応答しないので、待たずに外す。
  }
});

const mouse = (send, type, { x, y }, more = {}) => send("Input.dispatchMouseEvent", { type, x, y, ...more });
const LEFT = { button: "left", clickCount: 1 };

export const hover = (send, point) => mouse(send, "mouseMoved", point);

// 応答を待たずに続けて送る。押した後にページが止まっても、離す方が届くように。2 回目までの間に、別のページへ移らないように。
export async function click(send, point, count = 1) {
  await hover(send, point);
  const each = (clickCount) => ["mousePressed", "mouseReleased"].map((type) => mouse(send, type, point, { ...LEFT, clickCount }));
  await Promise.all(Array.from({ length: count }, (_, at) => each(at + 1)).flat());
}

// points の初めの点で押し、順に動かして、最後の点で離す。離す直前に fine を確かめ、偽なら離さずに取りやめる。check は、続けてよいかを確かめる関数。drop は、離す直前に呼ぶ関数。
// HTML5 のドラッグが始まると、Chrome はマウスの代わりに中身を渡してくる（dragIntercepted）。ユーザーのマウスを使う OS のドラッグは始まらない。
// どこで止まっても、始めの点に戻して離す（release）。
export async function drag(tabId, raw, points, { check, fine, drop, due }) {
  const [from, goal] = [points[0], points.at(-1)];
  const send = (method, parameters) => within(raw(method, parameters), due, "uncertain");
  let data = null;
  let entered = false;
  let held = false;
  const note = (source, method, parameters) => {
    if (source.tabId === tabId && method === "Input.dragIntercepted") data = { items: parameters.data.items, dragOperationsMask: parameters.data.dragOperationsMask };
  };
  const carry = async (point) => {
    await check();
    if (!data) return void (await mouse(send, "mouseMoved", point, { button: "left", buttons: 1 })); // 応答を待つ間に data が届く。
    await send("Input.dispatchDragEvent", { type: entered ? "dragOver" : "dragEnter", ...point, data });
    entered = true;
  };
  chrome.debugger.onEvent.addListener(note);
  try {
    await send("Input.setInterceptDrags", { enabled: true });
    await hover(send, from);
    await check();
    held = true;
    await mouse(send, "mousePressed", from, LEFT);
    await sleep(HOLD);
    for (const point of points.slice(1)) {
      await carry(point);
      await sleep(STEP);
    }
    await sleep(HOLD);
    await carry(goal);
    if (!(await fine())) return;
    await check();
    drop();
    if (data) await send("Input.dispatchDragEvent", { type: "drop", ...goal, data });
    held = false;
    await mouse(send, "mouseReleased", goal, LEFT);
  } finally {
    chrome.debugger.onEvent.removeListener(note);
    if (held) await within(release(raw, from), Date.now() + 1000, "uncertain").catch(() => {});
    raw("Input.setInterceptDrags", { enabled: false }).catch(() => {}); // 通信の記録中はつないだままなので、ユーザーのドラッグまで横取りしないように戻す。
  }
}

// 押したままのボタンを、point に戻して離す。HTML5 のドラッグを終えないまま外すと、そのタブはユーザーのマウスも受け付けなくなる。
const release = (send, point) => Promise.all([
  send("Input.dispatchDragEvent", { type: "dragCancel", ...point, data: { items: [], dragOperationsMask: 1 } }),
  mouse(send, "mouseMoved", point, { button: "left", buttons: 1 }),
  mouse(send, "mouseReleased", point, LEFT),
]);

// 途中で止まった後に離す。ユーザーが帯の「キャンセル」で外していれば、離すためだけにつなぎ直す。
export const free = (tabId, point) => attached(tabId, (send) => release(send, point), null); // ユーザーが alert を閉じるまで待つ。

const MODIFIERS = { Alt: 1, Control: 2, Meta: 4, Shift: 8 };
const KEYS = {
  Enter: [13, "\r"], Tab: [9], Escape: [27], Space: [32, " "], Backspace: [8], Delete: [46], Home: [36], End: [35], PageUp: [33], PageDown: [34],
  ArrowLeft: [37], ArrowUp: [38], ArrowRight: [39], ArrowDown: [40],
};

const SAME = { " ": "Space", "\r": "Enter", "\n": "Enter", "\t": "Tab" };

// 「Enter」「Shift+Tab」「a」などを読む。name は書き方をそろえたもので、重要操作の判定（page.js の weigh）もこれを使う。event は送る形。
export function keyOf(text) {
  const names = text === "+" ? ["+"] : text.split("+");
  const last = names.pop();
  const key = SAME[last] ?? last;
  const known = Object.hasOwn(KEYS, key);
  // ユーザーのクリップボードを、ページに貼ることも書き換えることもしない。
  const clipboard = (/^[cvx]$/i.test(key) && names.some((name) => name === "Control" || name === "Meta")) || (key === "Delete" && names.includes("Shift")); // Shift+Delete も切り取り
  if (clipboard || names.some((name) => !Object.hasOwn(MODIFIERS, name)) || !(known || /^[^\p{C}\p{Z}]$/u.test(key))) throw new Refused("key", { keys: [...Object.keys(KEYS), ...Object.keys(MODIFIERS).map((name) => name + "+")] });
  const modifiers = names.reduce((all, name) => all | MODIFIERS[name], 0);
  const plain = /^[a-z0-9]$/i.test(key); // 記号の番号は配列で違うので付けない。文字は text で入る。
  const [code, typed] = known ? KEYS[key] : [plain ? key.toUpperCase().charCodeAt(0) : 0, key];
  const event = {
    key: key === "Space" ? " " : key, windowsVirtualKeyCode: code, modifiers,
    code: known ? key : plain ? (/[0-9]/.test(key) ? `Digit${key}` : `Key${key.toUpperCase()}`) : "",
    ...(typed && !(modifiers & ~MODIFIERS.Shift) && { text: typed }),
  };
  return { name: [...names, key].join("+"), event };
}

export async function press(send, event) {
  await send("Input.dispatchKeyEvent", { type: event.text ? "keyDown" : "rawKeyDown", ...event });
  const { text, ...up } = event;
  await send("Input.dispatchKeyEvent", { type: "keyUp", ...up });
}
