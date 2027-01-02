// 会話ごとのタブグループ。持ち主（owner）はランタイムが決めた文字列で、中身は解釈しない。
//
// 持ち主ごとに、グループ（group）と、その会話が開いたタブ（tabs）の Chrome での番号と、画面に出す名前（who）を storage.session に残す。Chrome を終えるか、
// 拡張を読み込み直すと消えるので、番号が別のタブを指すようになった後に、前の所有が戻ることはない。
// 会話には、tabs の何番目かを番号として渡す。Chrome での番号は、メモリの節約で破棄されると変わるため。tabs からは何も除かない。
// ほかに渡ったタブの所は null にする。担当は、タブが今入っているグループで決まり、記録を後から合わせる（handover.js）。
// 会話が使えるのは、自分で開いたか、自分の click で開いたか、渡されて、今も自分のグループの中にあるタブだけ。操作のたびに find で確かめる。

import "./address.js";
import { lookUp, siteOf } from "./consent.js";
import { dialogOn, leaving, untilDialog } from "./dialogs.js";
import { moveInstruction } from "./instruction.js";
import { inTurn, Refused } from "./turns.js";

// グループか記録を変える仕事の順番。両方がそろうまでを 1 つにして、途中を handover.js に見せない。すぐに終わることだけを行い、中で会話の操作を待たない。
export const arrange = (work) => inTurn("groups", work);

chrome.tabs.onReplaced.addListener(async (added, removed) => {
  await arrange(async () => {
    for (const { owner, ...saved } of await owners()) {
      if (saved.tabs.includes(removed)) await save(owner, { ...saved, tabs: saved.tabs.map((id) => (id === removed ? added : id)) });
    }
    await moveInstruction(removed, added);
  });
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
    const { id, windowId } = await create(target.href, (await find(owner)).group?.windowId);
    return arrange(async () => {
      const group = await gather([id], windowId, (await find(owner)).group);
      const tabs = [...(await load(owner)).tabs, id];
      await save(owner, { group, tabs, who });
      await chrome.tabGroups.update(group, { title });
      return describe({ ...(await chrome.tabs.get(id)), number: tabs.length });
    });
  },

  async close(owner, { tab }) {
    // ページが閉じる確認を出すと、ユーザーが閉じるまで終わらない。次の操作まで待たせないように、途中で諦める。
    const found = await own(owner, tab);
    const shown = dialogOn(found.id);
    if (shown?.type === "beforeunload") throw new Refused("dialog", { dialog: shown }); // ほかのダイアログは、出たままでも閉じられる。
    return leaving(found, async () => {
      const closed = Promise.race([chrome.tabs.remove(found.id).then(() => true), new Promise((done) => setTimeout(done, 5000))]);
      const { result, dialog } = shown ? { result: await closed } : await untilDialog(found.id, closed);
      if (!result) throw new Refused("leaving", dialog && { dialog });
      return { tab };
    });
  },
};

// --- 担当によらない番号 ---

// ユーザーの画面（manage.js）と全タブ一覧に出すタブの番号には、この起動の印を付ける。Chrome を開き直すと、Chrome での番号は別のタブを指す。
const pin = chrome.storage.session.get("pin").then(async (saved) => {
  const mark = saved.pin ?? crypto.randomUUID().slice(0, 4);
  await chrome.storage.session.set({ pin: mark });
  return mark;
});
export const nameOf = async (id) => `${await pin}-${id}`;

export async function idOf(name) {
  const [mark, id] = name.split("-");
  const find = async () => chrome.tabs.get(Number(id)); // 番号の形でなければ、待たずに失敗する。
  const tab = mark === (await pin) && (await find().catch(() => null));
  if (!tab) throw new Refused("gone");
  return tab.id;
}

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

// 普通のウインドウの全部のタブと、担当の会話（holder）。シークレットは除く。
export async function survey() {
  const [all, held] = await Promise.all([chrome.tabs.query({ windowType: "normal" }), grouped()]);
  return all.filter(({ incognito }) => !incognito).map((tab) => {
    const holder = held.find(({ ids }) => ids.includes(tab.id));
    return { ...tab, holder: holder ? { owner: holder.owner, who: holder.who } : null };
  });
}

// 会話が扱えるページのタブか。ほかは、未割当でも取得できない。
export const usable = ({ url, pendingUrl }) => siteOf(url || pendingUrl || "") !== "";

// 会話に返す全タブ一覧。番号は、この会話が使えるタブにだけ付ける。target は、未割当のタブを担当する（handover.js の attach）ときの番号。holder の持ち主は、ランタイムが読める形に直す。
async function everyTab(owner) {
  const [windows, all, groups, mine] = await Promise.all([chrome.windows.getAll({ windowTypes: ["normal"] }), survey(), chrome.tabGroups.query({}), find(owner)]);
  return Promise.all(all.map(async (tab) => {
    const group = groups.find(({ id }) => id === tab.groupId);
    return {
      ...describe({ ...tab, number: mine.tabs.find(({ id }) => id === tab.id)?.number ?? null }),
      window: tab.windowId, index: tab.index, focused: windows.some(({ id, focused }) => id === tab.windowId && focused), pinned: tab.pinned, audible: tab.audible ?? false, muted: tab.mutedInfo?.muted ?? false,
      group: group ? { title: maskText(group.title ?? ""), color: group.color, collapsed: group.collapsed } : null,
      holder: tab.holder, target: !tab.holder && usable(tab) ? await nameOf(tab.id) : null,
    };
  }));
}

export async function own(owner, number) {
  const tab = (await find(owner)).tabs.find((each) => each.number === number);
  if (!tab) throw new Refused("tab");
  return tab;
}

// グループに入れる。なければ作る。
const gather = (ids, windowId, group) => chrome.tabs.group({ tabIds: ids, ...(group ? { groupId: group.id } : { createProperties: { windowId } }) });

// ユーザーに見せる、この会話の名前。
export const whoIs = async (owner) => (await load(owner)).who;

// click が開いたタブ（ids）を、この会話のグループに加える。前に出たら、ユーザーが見ていたタブ（seen）に戻す。
export const adopt = (owner, ids, seen) => arrange(async () => {
  const saved = await load(owner);
  let { group } = await find(owner); // 押したタブが閉じて、グループがなくなっていることがある。
  const found = [];
  for (const id of ids) {
    const tab = await chrome.tabs.get(id).catch(() => null);
    if (!tab) continue; // すぐに閉じた。
    saved.group = await gather([id], tab.windowId, group);
    group = { id: saved.group };
    if (tab.active && seen) await chrome.tabs.update(seen, { active: true }).catch(() => {});
    if (!saved.tabs.includes(id)) saved.tabs.push(id); // Chrome が先に同じグループに入れ、handover.js が加えていることがある。
    found.push(describe({ ...tab, active: false, number: saved.tabs.indexOf(id) + 1 }));
  }
  await save(owner, saved);
  return found;
});

// --- 担当（handover.js） ---

// 会話ごと、タブごとの操作の順番（inTurn の key）
export const turnOf = (owner, number) => `${owner} ${number}`;

// すべての会話の記録
export const owners = async () => Object.entries(await chrome.storage.session.get()).filter(([name]) => name.startsWith(PREFIX)).map(([name, saved]) => ({ owner: name.slice(PREFIX.length), ...saved }));

// ids のうち今あるタブの、今入っているグループの会話（now。管理しているグループの外なら null）と、記録のうえで持っている会話（held）とその番号
export async function places(ids) {
  const all = await owners();
  return (await chrome.tabs.query({})).filter(({ id }) => ids.includes(id)).map(({ id, groupId }) => ({
    id, now: all.find(({ group }) => group === groupId)?.owner ?? null,
    held: all.filter(({ tabs }) => tabs.includes(id)).map(({ owner, tabs }) => ({ owner, number: tabs.indexOf(id) + 1 })),
  }));
}

// 今のグループと記録が違うもの
export const strays = async (ids) => (await places(ids)).filter(({ now, held }) => held.length !== (now ? 1 : 0) || (now && held[0].owner !== now));

// 今グループのある会話の、持ち主と名前（who）と、使えるタブの Chrome での番号
async function grouped() {
  const all = await Promise.all((await owners()).map(async ({ owner, who }) => ({ owner, who, ...(await find(owner)) })));
  return all.filter(({ group }) => group).map(({ owner, who, tabs }) => ({ owner, who, ids: tabs.map(({ id }) => id) }));
}

// ids を to（{ owner, who, title }）のグループに入れる。to が null なら、グループの外に出す。できなければ、どれも動かさない。free なら、ほかの会話のグループにあるものは動かさずに断る。
export const regroup = (ids, to, free = false) => arrange(async () => {
  if (free && (await places(ids)).some(({ now }) => now && now !== to.owner)) throw new Refused("held");
  const moved = (work) => work.catch(() => { throw new Refused("unmoved"); });
  if (!to) return moved(chrome.tabs.ungroup(ids));
  const { group: old } = await find(to.owner);
  const { windowId } = await moved(chrome.tabs.get(ids[0]));
  const group = await moved(gather(ids, windowId, old));
  await save(to.owner, { ...(await load(to.owner)), group, who: to.who });
  await chrome.tabGroups.update(group, { title: to.title });
});

// 記録を、今のグループに合わせる。arrange の中で呼ぶ。
export async function record(found) {
  const changed = {};
  const edit = async (owner) => (changed[PREFIX + owner] ??= await load(owner));
  for (const { id, now, held } of found) {
    for (const { owner } of held) {
      if (owner === now) continue;
      const saved = await edit(owner);
      saved.tabs = saved.tabs.map((each) => (each === id ? null : each));
      changed[LEFT + id] = Date.now();
    }
    if (now && !held.some(({ owner }) => owner === now)) (await edit(now)).tabs.push(id);
  }
  await chrome.storage.session.set(changed);
}

// 会話に渡す、このタブの番号。持っていなければ null
export const numberIn = async (owner, id) => (await load(owner)).tabs.indexOf(id) + 1 || null;

// 会話が最後にこのタブを手放した時刻。なければ 0
const LEFT = "left:";
export const leftAt = async (id) => (await chrome.storage.session.get({ [LEFT + id]: 0 }))[LEFT + id];

// ユーザーが見ている画面を切り替えないように、裏で開く。
async function create(url, windowId) {
  if (windowId === undefined) {
    const last = await chrome.windows.getLastFocused({ windowTypes: ["normal"] }).catch(() => null);
    if (!last) return (await chrome.windows.create({ url, focused: false })).tabs[0]; // 窓が 1 つもない。
    windowId = last.id;
  }
  return chrome.tabs.create({ url, windowId, active: false });
}
