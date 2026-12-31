// 本人が画面で選んだ、サイトの段階と、全タブ一覧と閲覧履歴の取得の扱いを書く。書くのはここだけ。形は consent.js にある。重要操作の答えは、画面から consent.js の decide で書く。
import { addressOf, choose, EVERYWHERE, originsOf } from "./consent.js";

// サイトの段階を変える。level がなければ、決めていない状態に戻す。
export async function assign(name, level) {
  const { [name]: _, ...sites } = (await chrome.storage.local.get({ sites: {} })).sites;
  await chrome.storage.local.set({ sites: level ? { ...sites, [name]: level } : sites });
  await trim();
}

// 許可していないサイトの、Chrome の権限を返す。
async function trim() {
  const { sites, newcomer } = await chrome.storage.local.get({ sites: {}, newcomer: "ask" });
  if (newcomer !== "ask") return;
  const needed = Object.keys(sites).filter((name) => sites[name] !== "deny").flatMap((name) => originsOf(addressOf(name)));
  const { origins } = await chrome.permissions.getAll();
  const extra = origins.filter((origin) => /^http/.test(origin) && !needed.includes(origin));
  if (extra.length) await chrome.permissions.remove({ origins: extra });
}

// 権限を求めるのは、押した操作の中でなければならないので、書き終わるのを待たない。Chrome の確認が出るとこの画面は閉じることがあるが、
// 答えは書いてある。尋ねたことは、権限が下りると background.js が消す。下りなければ画面に残る。id は、押した確認の番号。設定からなら渡さない。
export function permit(name, level, id) {
  if (level !== "deny") chrome.permissions.request({ origins: originsOf(addressOf(name)) }).catch(() => {});
  choose(name, id).then(() => assign(name, level));
}

// 決めていないサイトの扱いを変える。
export function welcome(level) {
  if (level !== "ask") chrome.permissions.request({ origins: EVERYWHERE }).catch(() => {});
  chrome.storage.local.set({ newcomer: level }).then(trim);
}

// 全タブ一覧（tabs）か閲覧履歴（history）の取得の扱いを変える。閲覧履歴の Chrome の権限は、許可するときに求め、やめるときに返す。
export async function chooseLookup(name, choice) {
  if (name === "history") chrome.permissions[choice === "deny" ? "remove" : "request"]({ permissions: [name] }).catch(() => {});
  const { lookups } = await chrome.storage.local.get({ lookups: {} });
  await chrome.storage.local.set({ lookups: { ...lookups, [name]: choice } });
}

// 許可したのに、Chrome の権限がないサイトか。
export const lacking = async (name, level) => level !== "deny" && !(await chrome.permissions.contains({ origins: originsOf(addressOf(name)).slice(0, 1) }));
