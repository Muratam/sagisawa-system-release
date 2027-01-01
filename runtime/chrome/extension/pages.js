// ページの操作。FILES を文書ごとに 1 度入れ、結果が出るまで繰り返し呼ぶ。
//
// 操作のたびに、自分のタブか・本人が許可したサイトか・同じ文書かを確かめる。文書は documentId で指定するので、確かめた後に移ったページには届かない。
// 送った後に応答が途切れた操作は uncertain で返し、やり直さない。
import "./address.js";
import { allow, answered, consume } from "./consent.js";
import * as debug from "./debug.js";
import { causedBy, dialogOf, dialogOn, finish, forgetPassed, leaving, prepare, refuseStopped, reply, reveal, untilDialog } from "./dialogs.js";
import { descend, framesOf, outerOf, rise, seatOf, veilFrames } from "./frames.js";
import { consoleOf, errorsOf } from "./inspect.js";
import { endRecord, networkOf } from "./network.js";
import { adopt, describe, leftAt, own, whoIs } from "./tabs.js";
import { HOLD, inTurn, reasonOf, Refused, sleep, STEP, within } from "./turns.js";
import { noteAddress, resize, restore, viewOf } from "./viewport.js";

const PATIENCE = 5000; // 操作できるようになるまで
export const LOAD = 10000; // 読み込みと、wait の条件
export const PAUSE = 80;
const STILL = 500; // DOM が落ち着いたとみなす、変化のない時間
const SETTLE = 300; // 乗せたり押したりした後に、ページが変わるのを待つ時間
const MAX_BYTES = 3 * 1024 * 1024; // open_image の上限
const MAX_SIDE = 8000;
const MAX_PDF = 20 * 1024 * 1024; // ホスト間の応答の上限（peers/relay.py の _ANSWER）に収まる大きさ

export const until = (given, turn, usual) => Math.min(turn.due - 500, Date.now() + (given.timeout_ms ?? usual));

// --- 文書 ---

// 文書ごとの英字。Chrome を再起動しても前の ref と重ならないように、続きを storage.local に残す。
const newSerial = () => inTurn("serial", async () => {
  const { documents } = await chrome.storage.local.get({ documents: 0 });
  await chrome.storage.local.set({ documents: documents + 1 });
  let letters = "";
  for (let rest = documents + 1; rest > 0; rest = Math.floor((rest - 1) / 26)) letters = String.fromCharCode(97 + ((rest - 1) % 26)) + letters;
  return letters;
});

// 許可を確かめたタブ。needs は、このサイトに要る許可。枠の中（seat）を使うなら、ページには「読む」だけが要る。
async function enter(owner, given, turn, needs) {
  let tab;
  while (((tab = await own(owner, given.tab)), !tab.url || (tab.url === "about:blank" && tab.pendingUrl))) {
    await turn.check(); // 開いた直後で、まだ何も届いていない。
    await sleep(PAUSE);
  }
  if (tab.status === "unloaded") throw new Refused("unloaded");
  const from = { owner, tab: given.tab, place: tab.id, who: await whoIs(owner), request: turn.request };
  const seat = await seatOf(tab.id, given, turn);
  await allow(tab.url, seat ? "read" : needs, from);
  return { tab, from, seat };
}

const FILES = ["address.js", "elements.js", "stage.js", "pointer.js", "glow.js", "page.js", "receive.js", "embed.js", "motion.js", "sights.js", "guide.js", "measure.js", "notice.js"];
async function inject(options, turn) {
  const { result, dialog } = await untilDialog(options.target.tabId, within(chrome.scripting.executeScript(options), Math.min(turn.due, Date.now() + 15000), "stuck"));
  if (dialog) throw new Refused("dialog", { dialog });
  return result;
}

// 文書に、まだなければページの中の部品を入れる。前の会話から渡されたタブなら、その会話の ref などを使えなくする。
export async function ready(target, owner, turn) {
  const [{ result }] = await inject({ target, func: () => (typeof page !== "undefined" && typeof page.run === "function" ? page.owner : null) }, turn);
  if (!result) {
    await inject({ target, files: FILES }, turn);
    await inject({ target, world: "MAIN", files: ["notice.js"] }, turn); // 枠の中の知らせは使わない（dialogs.js）。
  }
  if (result !== owner) await inject({ target, func: (...all) => page.start(...all), args: [await newSerial(), owner] }, turn);
}

// 指定が指す文書。普通はページ自体で、枠の中なら frames.js が決める。above は外側の文書で、ページ自体なら空。
export async function look(owner, given, turn, needs) {
  const { tab, from, seat } = await enter(owner, given, turn, needs);
  refuseStopped(tab.id);
  try {
    const [{ documentId, result: url }] = await inject({ target: { tabId: tab.id }, func: () => location.href }, turn);
    await allow(url, seat ? "read" : needs, from); // 見てから入れるまでに、別のサイトへ移ったかもしれない。
    const target = { tabId: tab.id, documentIds: [documentId] };
    await ready(target, owner, turn);
    noteAddress(tab.id, url);
    const top = { tabId: tab.id, target, documentId, url, from, above: [] };
    return seat ? await descend(tab, top, seat, needs, turn) : top;
  } catch (error) {
    if (error instanceof Refused || error instanceof Gone) throw error;
    if (/No (document|frame|tab) with|was removed|No tab/i.test(error.message)) throw new Gone();
    throw new Refused("closed"); // 拡張が入れないページ（Chrome ウェブストア、エラーのページなど）
  }
}

export class Gone extends Error {} // 文書がなくなった。別のページへ移った。

// 移っている途中なら、次の文書か枠が現れるまで待つ look。
export async function reach(owner, given, turn, needs) {
  for (;;) {
    await turn.check();
    try {
      return await look(owner, given, turn, needs);
    } catch (error) {
      if (!(error instanceof Gone)) throw error;
      await sleep(PAUSE);
    }
  }
}

// ページの関数を 1 度呼ぶ。acts なら、応答が途切れたときに操作されたか分からない。
export async function call(found, operation, given, turn, acts) {
  let answer;
  try {
    const run = chrome.scripting.executeScript({ target: found.target, func: (...all) => page.run(...all), args: [operation, given, turn.due] });
    const { result, dialog } = await untilDialog(found.target.tabId, within(run, turn.due, acts ? "uncertain" : "stuck"));
    if (dialog) throw new Refused(acts ? "paused" : "dialog", { dialog });
    [{ result: answer }] = result;
  } catch (error) {
    if (error instanceof Refused) throw error;
    throw acts ? new Refused("uncertain") : new Gone();
  }
  if (!answer) throw acts ? new Refused("uncertain") : new Gone();
  const { refused, ...more } = answer;
  if (refused) throw new Refused(refused, more);
  return answer;
}

// 読み取り。途中でページが移ったら、新しいページで読む。
async function read(owner, operation, given, turn) {
  for (;;) {
    await turn.check();
    try {
      return await call(await look(owner, given, turn, "read"), operation, given, turn, false);
    } catch (error) {
      if (!(error instanceof Gone)) throw error;
      await sleep(PAUSE);
    }
  }
}

// 撮る間だけ隠したものを戻す。撮影が時間切れでも戻せるように、期限を別に取る。
function unveilPage(owner, { tab }, turn) {
  const due = Date.now() + 1000;
  const check = async () => {
    if (Date.now() > due) throw new Refused("late");
  };
  return read(owner, "veil", { tab, on: false }, { ...turn, due, check }).catch(() => {});
}

// 開発者向けの読み取り。ページには何も入れないので、読み込みの途中や、エラーのページでも読める。途中でページが移ったら、新しいページで読む。
const inspect = (work) => async (owner, given, turn) => {
  for (;;) {
    await turn.check();
    const { tab } = await enter(owner, given, turn, "read");
    refuseStopped(tab.id);
    const now = async () => (await chrome.webNavigation.getFrame({ tabId: tab.id, frameId: 0 }))?.documentId;
    const documentId = await now();
    const result = await work(tab.id, documentId, { ...given, floor: await leftAt(tab.id) }, turn);
    if (documentId && documentId === (await now())) return { title: maskText(tab.title ?? ""), url: maskAddress(tab.url), ...result };
    await sleep(PAUSE);
  }
};

// 要素が操作できるようになるまで繰り返し、できたら操作する。重要操作なら、本人の許可を使う。
// approved は、consume が本人の許可を確かめた印。outer は、枠の外側の文。引数（given）は別のホストからも届くので、その中の同じ名前のものは使わない。
export async function act(owner, operation, given, turn, approved) {
  const end = until(given, turn, PATIENCE);
  for (;;) {
    await turn.check();
    let found;
    let answer = { wait: "missing" };
    try {
      found = await look(owner, given, turn, "operate");
      forgetPassed(found.tabId);
      const { wait, words, ...more } = await outerOf(found, turn);
      answer = wait ? { wait, ...more } : await call(found, operation, { ...given, approved, outer: words }, turn, true);
    } catch (error) {
      if (!(error instanceof Gone)) throw error;
    }
    if (answer.important) {
      approved = await consume(found.documentId, answer.important, found.url, found.from, Boolean(answer.wanted));
      if (answer.wanted) return answer; // 許可はあるが、ファイルの中身がまだ届いていない。
      continue;
    }
    if (!answer.wait) return { ...answer, found, approved };
    const { wait, ...more } = answer;
    if (Date.now() >= end) throw new Refused(wait, more);
    await sleep(PAUSE);
  }
}

// --- タブの移動 ---

async function settle(owner, given, turn) {
  const end = until(given, turn, LOAD);
  let tab;
  do {
    await sleep(PAUSE);
    await turn.check();
    tab = await own(owner, given.tab);
  } while ((tab.status === "loading" || tab.pendingUrl) && Date.now() < end && !dialogOn(tab.id));
  const dialog = dialogOn(tab.id);
  return { ...describe(tab), ...(tab.pendingUrl && tab.pendingUrl !== tab.url && { pending: maskAddress(tab.pendingUrl) }), ...(dialog && { dialog }) };
}

const move = (go) => async (owner, given, turn) => {
  const tab = await own(owner, given.tab);
  refuseStopped(tab.id);
  return leaving(tab, async () => {
    await turn.check(); // 調べる間に、停止されたかもしれない。
    await untilDialog(tab.id, within(go(tab.id, given), until(given, turn, LOAD), "pending"));
    return settle(owner, given, turn).catch(() => { throw new Refused("pending"); }); // もう移り始めている。途中でほかに渡されたときなど。
  });
};

const history = (go) => move((id) => go(id).catch((error) => { throw /history/i.test(error.message) ? new Refused("history") : error; }));

// --- 入力 ---

// 押した直後に、そのタブから開いたタブ。openerTabId は前に出ているタブになることがあるので、使わない。
async function catchTabs(tabId, work) {
  const opened = [];
  const note = (details) => details.sourceTabId === tabId && opened.push(details.tabId);
  chrome.webNavigation.onCreatedNavigationTarget.addListener(note);
  try {
    const result = await work();
    await sleep(SETTLE);
    return { result, opened };
  } finally {
    chrome.webNavigation.onCreatedNavigationTarget.removeListener(note);
  }
}

// 操作した後の応答。押すと閉じるページもあるので、タブがなくても、操作できたことを返す。
export async function after(owner, given, target) {
  try {
    const tab = await own(owner, given.tab);
    const { url, status } = describe(tab);
    const dialog = dialogOf(tab.id);
    return { tab: given.tab, target, url, status, ...(dialog && { dialog }) };
  } catch (error) {
    if (error.message !== "tab") throw error;
    return { tab: given.tab, target, closed: true };
  }
}

// act の後、点（box）をページの表示範囲での位置に直す。枠の外側の準備を待つ間は、中の見張りを外し、act からやり直す。kind は見張る入力。
async function raise(owner, operation, given, turn, end, kind, approved) {
  for (;;) {
    const aimed = await act(owner, operation, given, turn, approved);
    approved = aimed.approved;
    const { wait, box, ...more } = await rise(aimed.found, aimed.box, kind, turn).catch(async (error) => {
      await unwatch(aimed.found);
      throw error instanceof Gone ? new Refused("elsewhere") : error; // まだ何も送っていない。
    });
    if (!wait) return { ...aimed, box };
    await unwatch(aimed.found);
    if (Date.now() >= end) throw new Refused(wait, more);
    await sleep(PAUSE);
  }
}

// 本物の入力。狙った要素に届くまで、確かめ直して送る。送り直すのは、別の要素に当たってページに渡さずに捨てたと分かるときだけ。
export async function real(owner, operation, given, turn, send) {
  const end = until(given, turn, PATIENCE);
  let approved;
  for (;;) {
    const aimed = await raise(owner, operation, given, turn, end, operation === "aim" ? "key" : "mouse", approved);
    approved = aimed.approved;
    const { tabId } = aimed.found;
    causedBy(tabId, aimed.target?.name || aimed.target?.text || given.key || "");
    const sent = within(send(aimed), turn.due, "uncertain").catch(async (error) => {
      // 送る途中でつながりが切れた。押して閉じたのなら届いている。
      if (!(error instanceof Refused) && !(await chrome.tabs.get(tabId).catch(() => null))) return;
      await unwatch(aimed.found, aimed.box);
      throw new Refused("uncertain");
    });
    if ((await untilDialog(tabId, sent)).dialog) {
      // 届いて、ダイアログが出た。残り（ボタンを離すなど）は、閉じて動き出したときに済ませるので、それまでつないでおく。
      aimed.stopped = true;
      finish(tabId, sent).then(() => unwatch(aimed.found, aimed.box)).catch(() => {});
      if (operation === "drag" && !aimed.dropped) throw new Refused("paused", { dialog: dialogOn(tabId) }); // まだ離していない。動き出したら、元に戻して離す。
      return aimed;
    }
    const strayed = await unguardAbove(aimed.found);
    const seen = await call(aimed.found, "landed", {}, turn, true).catch(async (error) => {
      if (error.message === "uncertain" && Date.now() < turn.due) return { hit: true }; // 届いて、別のページへ移った。
      if (error.message === "paused") return unwatch(aimed.found, aimed.box).then(() => ({ hit: true })); // 届いた直後に、ダイアログが出た。
      await unwatch(aimed.found, aimed.box);
      throw error;
    });
    if (seen.cut) throw new Refused("uncertain"); // ダブルクリックの 1 回目だけが届いた。
    if (seen.hit) return aimed;
    if (!seen.missed && !strayed) throw new Refused("uncertain");
    if (Date.now() >= end) throw new Refused("elsewhere");
  }
}

// 途中で止まった入力の後始末。押したままなら離し、見張りを外す。残すと、本人のクリックまで捨ててしまう。
// ダイアログなどでページが止まっていれば、応答だけ先に返し、動き出したときに行う。
async function unwatch({ tabId, target, above }, box) {
  const outside = unguardAbove({ above });
  const run = async (operation) => (await chrome.scripting.executeScript({ target, func: (name) => page.run(name, {}, Infinity), args: [operation] }))[0].result;
  const clean = async () => {
    if ((await run("halt"))?.held) await debug.free(tabId, box);
    await run("landed");
  };
  await within(clean(), Date.now() + 1000, "uncertain").catch(() => {});
  await outside;
}

// 枠の外側の文書の見張りを外し、そこに届いて捨てた入力があったかを返す。
async function unguardAbove({ above }) {
  const seen = above.map(({ target }) => within(chrome.scripting.executeScript({ target, func: () => page.run("landed", {}, Infinity) }), Date.now() + 1000, "stuck").then(([{ result }]) => result?.missed, () => false));
  return (await Promise.all(seen)).some(Boolean);
}

// 押す操作。開いたタブを、この会話に加える。
async function push(owner, given, turn, work) {
  const { id, windowId } = await own(owner, given.tab);
  const [seen] = await chrome.tabs.query({ active: true, windowId });
  const { result: done, opened } = await catchTabs(id, work);
  const added = opened.length ? { opened: await adopt(owner, opened, seen?.id) } : {};
  return { ...(await after(owner, given, done.target)), ...(done.to && { to: done.to }), ...added };
}

// 本物のマウス入力（real）で押す。帯が出るので、本人かチャットが選んだときだけ使う。少し遅れて出るダイアログにも答えられるように、push が終わるまでつないでおく。
async function mouse(owner, operation, given, turn, send) {
  const { tabId } = await reach(owner, given, turn, "operate"); // 許可がなければ、帯を出さずに断る。
  return debug.attached(tabId, (raw) => push(owner, given, turn, () => real(owner, operation, given, turn, (aimed) => send(raw, aimed))));
}

// ドラッグで通る点。初めは小刻みに動かして、ドラッグとして始めさせる。
function path(from, goal) {
  const [dx, dy] = [goal.x - from.x, goal.y - from.y];
  const far = Math.hypot(dx, dy) || 1;
  const parts = [0, ...[3, 6, 10].filter((step) => step < far).map((step) => step / far), ...Array.from({ length: 10 }, (_, i) => (i + 1) / 10)];
  return parts.map((part) => ({ x: from.x + dx * part, y: from.y + dy * part }));
}

// 合成のドラッグ。離す所が重要操作に変わっていたら、元に戻して判定からやり直す（そこで尋ねることになる）。
async function pull(owner, given, turn, due) {
  const end = until(given, turn, PATIENCE);
  let approved;
  for (;;) {
    const aimed = await act(owner, "drag", given, turn, approved);
    approved = aimed.approved;
    const step = async (operation, point = {}) => {
      await turn.check();
      return call(aimed.found, operation, point, { ...turn, due }, true);
    };
    try {
      await step("grab");
      await sleep(HOLD);
      for (const point of path(aimed.box, aimed.goal).slice(1)) {
        await step("pull", point);
        await sleep(STEP);
      }
      await sleep(HOLD);
      await step("pull", aimed.goal);
      if ((await step("release", aimed.goal)).fine) return aimed;
    } catch (error) {
      await unwatch(aimed.found, aimed.box);
      throw new Refused("uncertain", error.more);
    }
    if (Date.now() >= end) throw new Refused("elsewhere");
  }
}

export const pages = {
  async navigate(owner, given, turn) {
    const target = URL.parse(given.url);
    if (!["http:", "https:"].includes(target?.protocol)) throw new Refused("url");
    if (given.url.includes("***")) throw new Refused("masked");
    return move((id) => chrome.tabs.update(id, { url: target.href }))(owner, given, turn);
  },
  back: history((id) => chrome.tabs.goBack(id)),
  forward: history((id) => chrome.tabs.goForward(id)),
  reload: move((id) => chrome.tabs.reload(id)),

  snapshot: (owner, given, turn) => read(owner, "snapshot", { ...given, limit: given.limit ?? 200 }, turn),
  text: (owner, given, turn) => read(owner, "text", { ...given, limit: given.limit ?? 5000 }, turn),
  find: (owner, given, turn) => read(owner, "find", { ...given, limit: given.limit ?? 20 }, turn),
  extract: (owner, given, turn) => read(owner, "extract", { ...given, limit: given.limit ?? 50 }, turn),

  console: inspect(consoleOf),
  errors: inspect(errorsOf),

  async network(owner, given, turn) {
    if (given.record === false) await endRecord((await own(owner, given.tab)).id);
    const { tab } = await enter(owner, given, turn, "read");
    return { title: maskText(tab.title ?? ""), url: maskAddress(tab.url), ...(await networkOf(tab.id, owner, given, turn)) };
  },

  // 裏のタブでは、大きさが変わってもページに知らせが届かないので、少しの間描かせる。
  async viewport(owner, given, turn) {
    if (given.reset) await restore((await own(owner, given.tab)).id); // 許可のないサイトに移った後でも戻せる。
    const { tabId, url } = await reach(owner, given, turn, "read");
    const { width } = given;
    if (!given.reset && !width && ["height", "scale", "mobile"].some((name) => name in given)) throw new Refused("size");
    if (given.reset || width) {
      await debug.attached(tabId, async () => {
        await turn.check(); // 読み込みとつなぐのを待つ間に、停止されたかもしれない。
        if (!given.reset) await resize(tabId, owner, given, url, turn.due);
        await sleep(SETTLE);
      });
    }
    const { width: wide, height, ratio } = await read(owner, "frame", { tab: given.tab }, turn);
    return { ...viewOf(tabId), width: wide, height, scale: ratio };
  },

  // reload を付けると、描かせながら読み込み直して測る。付けなければ、今のページの分を読むだけで、帯は出ない。
  async performance(owner, given, turn) {
    if (!given.reload) return read(owner, "measure", { tab: given.tab }, turn);
    const before = await reach(owner, given, turn, "read");
    return debug.attached(before.tabId, async () => {
      await turn.check();
      const { dialog } = await move((id) => chrome.tabs.reload(id, { bypassCache: given.reload === "fresh" }))(owner, given, turn);
      if (dialog) throw new Refused("pending", { dialog });
      try {
        if ((await reach(owner, given, turn, "read")).documentId === before.documentId) throw new Refused("pending"); // 応答がまだない。
        await pages.wait(owner, { tab: given.tab, until: "still" }, turn).catch((error) => { if (error.message !== "timeout") throw error; });
        return await read(owner, "measure", { tab: given.tab }, turn);
      } catch (error) {
        throw ["closed", "dialog", "late", "stopped", "stuck", "tab"].includes(error.message) ? new Refused("pending", error.more) : error; // もう読み込み直している。
      }
    });
  },

  async click(owner, given, turn) {
    const aimed = { ...given, gesture: "click" };
    return given.real ? mouse(owner, "click", aimed, turn, (send, { box }) => debug.click(send, box)) : push(owner, given, turn, () => act(owner, "click", aimed, turn));
  },

  async double_click(owner, given, turn) {
    const aimed = { ...given, gesture: "double_click" };
    if (given.real) return mouse(owner, "click", aimed, turn, (send, { box }) => debug.click(send, box, 2));
    return push(owner, given, turn, async () => {
      const done = await act(owner, "click", aimed, turn);
      if ((await call(done.found, "again", {}, turn, true)).cut) throw new Refused("uncertain");
      return done;
    });
  },

  right_click: (owner, given, turn) => push(owner, given, turn, () => act(owner, "click", { ...given, gesture: "right_click" }, turn)),

  async drag(owner, given, turn) {
    const due = turn.due - 2000; // 止まったときに、離して応答するまでの分を残す。
    const { tabId, above, documentId } = await reach(owner, given, turn, "operate");
    if (given.real && above.length) throw new Refused("unframed");
    const goal = given.to.ref && (await seatOf(tabId, { ref: given.to.ref }, turn, "to"));
    if (goal ? goal.holder !== documentId : given.to.ref && above.length) throw new Refused("unframed", { argument: "to" });
    return !given.real ? push(owner, given, turn, () => pull(owner, given, turn, due)) : mouse(owner, "drag", given, turn, (send, aimed) => {
      const { found, box, goal } = aimed;
      const check = async () => {
        await turn.check();
        if (aimed.stopped) throw new Refused("paused");
      };
      return debug.drag(found.tabId, send, path(box, goal), { check, due, drop: () => (aimed.dropped = true), fine: async () => (await call(found, "carry", goal, { ...turn, due }, true)).fine });
    });
  },

  async hover(owner, given, turn) {
    const work = async (send) => {
      const aimed = send ? await raise(owner, "hover", given, turn, until(given, turn, PATIENCE), "") : await act(owner, "hover", given, turn);
      if (send) await within(debug.hover(send, aimed.box), turn.due, "uncertain");
      await sleep(SETTLE);
      return aimed.target;
    };
    const target = given.real ? await debug.attached((await reach(owner, given, turn, "operate")).tabId, work) : await work();
    return after(owner, given, target);
  },

  async focus(owner, given, turn) {
    return after(owner, given, (await act(owner, "focus", given, turn)).target);
  },

  // 押した後の状態は、ページが遅れて変えることがあるので、待って確かめる。裏のタブではページのタイマーが 1 秒ほど遅れる。
  async check(owner, given, turn) {
    const checked = given.checked ?? true;
    const { target, same = false, found } = await act(owner, "toggle", { ...given, checked, gesture: "check" }, turn);
    let now = { met: true, target };
    for (const end = Math.min(turn.due - 500, Date.now() + 3000); !same; await sleep(PAUSE)) {
      now = await call(found, "marked", { ...given, checked, ref: target.ref }, turn, false).catch((error) => {
        if (error instanceof Gone) return { met: true, target }; // 押すと別のページへ移った。
        throw new Refused("uncertain", error.more);
      });
      if (now.met) break;
      if (Date.now() >= end) throw new Refused("uncertain", now.target ? { target: now.target } : {});
    }
    return { ...(await after(owner, given, now.target)), changed: !same };
  },

  async press(owner, given, turn) {
    const { name, event } = debug.keyOf(given.key);
    const { tabId } = await reach(owner, given, turn, "operate");
    return debug.attached(tabId, async (send) => {
      const { target } = await real(owner, "aim", { ...given, key: name }, turn, () => debug.press(send, event));
      await sleep(150);
      return after(owner, given, target);
    });
  },

  async fill(owner, given, turn) {
    return after(owner, given, (await act(owner, "fill", given, turn)).target);
  },

  async select(owner, given, turn) {
    return after(owner, given, (await act(owner, "select", given, turn)).target);
  },

  // 出ているダイアログを読む。accept があれば答える。止まったページには何も入れないので、look は使わない。
  async dialog(owner, given, turn) {
    const { tab, from } = await enter(owner, given, turn, "accept" in given ? "operate" : "read");
    reveal(tab.id);
    if (!("accept" in given)) return { dialog: null, ...(await after(owner, given, null)) };
    const { cause, answer, important } = prepare(tab.id, given);
    if (important) {
      const { documentId } = await chrome.webNavigation.getFrame({ tabId: tab.id, frameId: 0 });
      await consume(documentId, { ...important, title: maskText(tab.title ?? "") }, tab.url, from);
    }
    await turn.check();
    // 答えた後に続けて出るものにも、答えられるようにつないでおく。
    return debug.connected(tab.id, () => push(owner, given, turn, async () => {
      forgetPassed(tab.id);
      causedBy(tab.id, cause);
      await reply(tab.id, given.id, answer, turn.due);
      return { target: null };
    }));
  },

  // 裏のタブでは描画が止まり、続きを読み込む仕掛けも動かないので、動かす間だけ描かせる。
  async scroll(owner, given, turn) {
    const { tabId } = await reach(owner, given, turn, "read");
    return debug.attached(tabId, async () => {
      await read(owner, "scroll", given, turn);
      await sleep(400);
      return read(owner, "position", given, turn);
    });
  },

  async wait(owner, given, turn) {
    const end = until(given, turn, LOAD);
    const kind = given.until ?? "visible";
    if (kind === "url" && !given.url && !given.from) throw new Refused("target");
    for (;;) {
      await turn.check();
      const now = await own(owner, given.tab);
      const tab = describe(now);
      let found = null;
      if (kind === "load") found = tab.status === "complete" && {};
      else if (kind === "url") found = (!given.url || tab.url.includes(given.url)) && (!given.from || tab.url !== given.from) && {};
      else if (kind === "allowed") found = (await answered({ owner, tab: given.tab, address: now.url, frames: await framesOf(now.id) })) && {};
      else if (kind === "still") {
        const { quiet, complete } = await read(owner, "quiet", given, turn);
        found = complete && quiet >= STILL && {};
      } else {
        const { met, target } = await read(owner, "check", { ...given, until: kind }, turn).catch((error) => {
          if (kind === "hidden" && error.message === "stale") return { met: true }; // 文書ごと消えた。
          throw error;
        });
        found = met && { target };
      }
      if (found) return { ...tab, ...found };
      if (Date.now() >= end) throw new Refused("timeout", { url: tab.url, status: tab.status });
      await sleep(PAUSE);
    }
  },

  async screenshot(owner, given, turn) {
    const { tabId, above } = await reach(owner, given, turn, "read");
    if (above.length) throw new Refused("unframed");
    return debug.attached(tabId, async (send) => {
      let unveil = () => {};
      try {
        const frame = await read(owner, "frame", { ...given, shoot: true }, turn);
        const from = given.offset ?? 0;
        const [width, height] = [Math.min(frame.width, MAX_SIDE), Math.min(frame.height - from, MAX_SIDE)].map(Math.round);
        if (height <= 0) throw new Refused("range", { total: Math.round(frame.height) });
        await sleep(200); // 裏のタブが描き終わるまで
        unveil = await veilFrames(tabId, owner, turn);
        await read(owner, "veil", { tab: given.tab, on: true }, turn);
        for (const [format, scale] of [["png", 1], ["jpeg", 1], ["jpeg", 0.5]]) {
          const clip = { x: frame.x, y: frame.y + from, width, height, scale: scale / frame.ratio };
          const shot = send("Page.captureScreenshot", { format, clip, captureBeyondViewport: !frame.inside, ...(format === "jpeg" && { quality: 80 }) });
          const { data } = await within(shot, turn.due, "stuck");
          if ((data.length * 3) / 4 > MAX_BYTES) continue;
          const next = from + height < Math.round(frame.height) ? from + height : null;
          return { image: data, format, width: Math.round(width * scale), height: Math.round(height * scale), scale, total: Math.round(frame.height), next };
        }
        throw new Refused("heavy");
      } finally {
        await unveil();
        await unveilPage(owner, given, turn);
      }
    });
  },

  async pdf(owner, given, turn) {
    const { tabId } = await reach(owner, given, turn, "read");
    return debug.attached(tabId, async (send) => {
      const unveil = await veilFrames(tabId, owner, turn);
      try {
        await read(owner, "veil", { tab: given.tab, on: true }, turn);
        const { data } = await within(send("Page.printToPDF", { printBackground: true, preferCSSPageSize: true }), turn.due, "stuck");
        if ((data.length * 3) / 4 > MAX_PDF) throw new Refused("heavy");
        return { image: data, format: "pdf" };
      } finally {
        await unveil();
        await unveilPage(owner, given, turn);
      }
    });
  },

  async batch(owner, { tab, steps }, turn) {
    const results = [];
    let kept = false;
    const run = async () => {
      while (results.length < steps.length) {
        const { action, ...given } = steps[results.length];
        // つなぎを外すと、本物の入力で乗せて開いたメニューが消えることがあるので、残りの間つないだままにする。
        if (!kept && action === "hover" && given.real) {
          kept = true;
          const { tabId } = await reach(owner, { ...given, tab }, turn, "operate");
          return debug.attached(tabId, run);
        }
        await turn.check();
        results.push({ action, ...(await pages[action](owner, { ...given, tab }, turn)) });
      }
    };
    try {
      await run();
    } catch (error) {
      const { reason, more } = reasonOf(error);
      throw new Refused(reason, { ...more, step: results.length + 1, results });
    }
    return { tab, results };
  },
};
