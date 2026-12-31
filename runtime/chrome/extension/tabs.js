// 会話ごとのタブグループ。持ち主（owner）はランタイムが決めた文字列で、中身は解釈しない。
//
// 持ち主ごとに、グループ（group）と、その会話が開いたタブ（tabs）の Chrome での番号と、画面に出す名前（who）を storage.session に残す。Chrome を終えるか、
// 拡張を読み込み直すと消えるので、番号が別のタブを指すようになった後に、前の所有が戻ることはない。
// 会話には、tabs の何番目かを番号として渡す。Chrome での番号は、メモリの節約で破棄されると変わるため。tabs からは何も除かない。
// ほかに渡したタブの所は null にする（handover.js）。
// 会話が使えるのは、自分で開いたか、自分の click で開いたか、渡されて、今も自分のグループの中にあるタブだけ。操作のたびに find で確かめる。

import "./address.js";
import { lookUp } from "./consent.js";
import { dialogOn, leaving, untilDialog } from "./dialogs.js";
import { inTurn, Refused } from "./turns.js";

chrome.tabs.onReplaced.addListener(async (added, removed) => {
  for (const [name, { tabs }] of Object.entries(await chrome.storage.session.get())) {
    if (!tabs?.includes(removed)) continue;
    const owner = name.slice(PREFIX.length);
    await inTurn(owner, async () => {
      const saved = await load(owner);
      await save(owner, { ...saved, tabs: saved.tabs.map((id) => (id === removed ? added : id)) });
    });
  }
});

export const tabs = {
  async tabs(owner, { scope, who }, { request }) {
    if (scope === "all") {
      await lookUp("tabs", {}, [], { owner, who: (await whoIs(owner)) || who, request });
      return { tabs: await everyTab(owner) };
    }
    const { tabs } = await find(owner);
    return { tabs: tabs.map(describe) };
  },

  async group(owner) {
    const { group, tabs } = await find(owner);
    return { group: group && { title: group.title, color: group.color, collapsed: group.collapsed, tabs: tabs.length } };
  },

  async open(owner, { url, title, who }) {
    const target = URL.parse(url);
    if (!["http:", "https:"].includes(target?.protocol)) throw new Refused("url");
    if (url.includes("***")) throw new Refused("masked");
    const { group: old } = await find(owner);
    const { id, windowId } = await create(target.href, old?.windowId);
    const group = await gather([id], windowId, old);
    const tabs = [...(await load(owner)).tabs, id];
    await save(owner, { group, tabs, who });
    await chrome.tabGroups.update(group, { title });
    return describe({ ...(await chrome.tabs.get(id)), number: tabs.length });
  },

  async close(owner, { tab }) {
    // ページが閉じる確認を出すと、本人が閉じるまで終わらない。次の操作まで待たせないように、途中で諦める。
    const found = await own(owner, tab);
    const shown = dialogOn(found.id);
    if (shown?.type === "beforeunload") throw new Refused("dialog", { dialog: shown }); // ほかのダイアログは、出たままでも閉じられる。
    return leaving(found, async () => {
      const closed = Promise.race([chrome.tabs.remove(found.id).then(() => true), new Promise((done) => setTimeout(done, 5000))]);
      const { result, dialog } = shown ? { result: await closed } : await untilDialog(found.id, closed);
      if (!result) throw new Refused("held", dialog && { dialog });
      return { tab };
    });
  },
};

const PREFIX = "owner:";
const load = async (owner) => (await chrome.storage.session.get({ [PREFIX + owner]: { group: null, tabs: [], who: "" } }))[PREFIX + owner];
const save = (owner, saved) => chrome.storage.session.set({ [PREFIX + owner]: saved });

export const describe = ({ number, title, url, pendingUrl, status, active }) => ({ tab: number, title: maskText(title ?? ""), url: maskAddress(url || pendingUrl || "") ?? "", status, active });

// 今のグループ（なければ null）と、今使えるタブ。タブには、会話に渡す番号（number）を添える。
async function find(owner) {
  const saved = await load(owner);
  const group = saved.group && (await chrome.tabGroups.get(saved.group).catch(() => null));
  if (!group) return { group: null, tabs: [] };
  const inside = await chrome.tabs.query({ groupId: group.id });
  const tabs = inside.map((tab) => ({ ...tab, number: saved.tabs.indexOf(tab.id) + 1 })).filter((tab) => tab.number);
  return { group, tabs };
}

// 普通のウインドウの全部のタブ。シークレットは除く。番号は、この会話が使えるタブにだけ付ける。holder は担当の会話で、持ち主はランタイムが読める形に直す。
async function everyTab(owner) {
  const [windows, all, groups, held, mine] = await Promise.all([chrome.windows.getAll({ windowTypes: ["normal"] }), chrome.tabs.query({ windowType: "normal" }), chrome.tabGroups.query({}), grouped(), find(owner)]);
  return all.filter(({ incognito }) => !incognito).map((tab) => {
    const group = groups.find(({ id }) => id === tab.groupId);
    const holder = held.find(({ ids }) => ids.includes(tab.id));
    return {
      ...describe({ ...tab, number: mine.tabs.find(({ id }) => id === tab.id)?.number ?? null }),
      window: tab.windowId, index: tab.index, focused: windows.some(({ id, focused }) => id === tab.windowId && focused), pinned: tab.pinned, audible: tab.audible ?? false, muted: tab.mutedInfo?.muted ?? false,
      group: group ? { title: maskText(group.title ?? ""), color: group.color, collapsed: group.collapsed } : null,
      holder: holder ? { owner: holder.owner, who: holder.who } : null,
    };
  });
}

export async function own(owner, number) {
  const tab = (await find(owner)).tabs.find((each) => each.number === number);
  if (!tab) throw new Refused("tab");
  return tab;
}

// グループに入れる。なければ作る。
const gather = (ids, windowId, group) => chrome.tabs.group({ tabIds: ids, ...(group ? { groupId: group.id } : { createProperties: { windowId } }) });

// 本人に見せる、この会話の名前。
export const whoIs = async (owner) => (await load(owner)).who;

// click が開いたタブ（ids）を、この会話のグループに加える。前に出たら、本人が見ていたタブ（seen）に戻す。
export const adopt = (owner, ids, seen) => inTurn(owner, async () => {
  const saved = await load(owner);
  let { group } = await find(owner); // 押したタブが閉じて、グループがなくなっていることがある。
  const found = [];
  for (const id of ids) {
    const tab = await chrome.tabs.get(id).catch(() => null);
    if (!tab) continue; // すぐに閉じた。
    saved.group = await gather([id], tab.windowId, group);
    group = { id: saved.group };
    if (tab.active && seen) await chrome.tabs.update(seen, { active: true }).catch(() => {});
    saved.tabs.push(id);
    found.push(describe({ ...tab, active: false, number: saved.tabs.length }));
  }
  await save(owner, saved);
  return found;
});

// --- 引き渡し（handover.js） ---

// 会話ごと、タブごとの操作の順番（inTurn の key）
export const turnOf = (owner, number) => `${owner} ${number}`;

const owners = async () => Object.entries(await chrome.storage.session.get()).filter(([name]) => name.startsWith(PREFIX)).map(([name, { tabs }]) => ({ owner: name.slice(PREFIX.length), tabs }));

// ids のどれかを持つ会話と、その番号。グループの外に出されたタブも、戻せば使えるので含める。
export const holders = async (ids) =>
  (await owners()).map(({ owner, tabs }) => ({ owner, numbers: ids.map((id) => tabs.indexOf(id) + 1).filter(Boolean) })).filter(({ numbers }) => numbers.length);

// 今グループのある会話の、持ち主と名前（who）とグループの題（title）と、使えるタブの Chrome での番号
export async function grouped() {
  const all = await Promise.all((await owners()).map(async ({ owner }) => ({ owner, who: await whoIs(owner), ...(await find(owner)) })));
  return all.filter(({ group }) => group).map(({ owner, who, group, tabs }) => ({ owner, who, title: group.title, ids: tabs.map(({ id }) => id) }));
}

// ids を to（{ owner, who, title }）のグループに入れる。to が null なら、グループの外に出す。できなければ、どれも動かさない。
export async function regroup(ids, to) {
  const moved = (work) => work.catch(() => { throw new Refused("unmoved"); });
  if (!to) return moved(chrome.tabs.ungroup(ids));
  return inTurn(to.owner, async () => {
    const { group: old } = await find(to.owner);
    const { windowId } = await moved(chrome.tabs.get(ids[0]));
    const group = await moved(gather(ids, windowId, old));
    await save(to.owner, { ...(await load(to.owner)), group, who: to.who });
    await chrome.tabGroups.update(group, { title: to.title });
  });
}

// ids を今の会話から除き、to に加える。戻り値は、to での番号（ids の順）。
export async function reassign(ids, to) {
  const from = (await holders(ids)).map(({ owner }) => owner);
  return inTurn([...new Set([...from, ...(to ? [to.owner] : [])])], async () => {
    const changed = {};
    for (const owner of from) {
      const saved = await load(owner);
      changed[PREFIX + owner] = { ...saved, tabs: saved.tabs.map((id) => (ids.includes(id) ? null : id)) };
      for (const id of ids) if (saved.tabs.includes(id)) changed[LEFT + id] = Date.now();
    }
    let numbers = [];
    if (to) {
      const saved = changed[PREFIX + to.owner] ?? (await load(to.owner));
      changed[PREFIX + to.owner] = { ...saved, tabs: [...saved.tabs, ...ids] };
      numbers = ids.map((_, at) => saved.tabs.length + at + 1);
    }
    await chrome.storage.session.set(changed);
    return numbers;
  });
}

// 会話が最後にこのタブを手放した時刻。なければ 0
const LEFT = "left:";
export const leftAt = async (id) => (await chrome.storage.session.get({ [LEFT + id]: 0 }))[LEFT + id];

// 本人が見ている画面を切り替えないように、裏で開く。
async function create(url, windowId) {
  if (windowId === undefined) {
    const last = await chrome.windows.getLastFocused({ windowTypes: ["normal"] }).catch(() => null);
    if (!last) return (await chrome.windows.create({ url, focused: false })).tabs[0]; // 窓が 1 つもない。
    windowId = last.id;
  }
  return chrome.tabs.create({ url, windowId, active: false });
}
