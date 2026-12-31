// 本人が画面で選んだ、サイトの段階を書く。書くのはここだけ。形は consent.js にある。重要操作の答えは、画面から consent.js の decide で書く。
import { addressOf, EVERYWHERE, originsOf } from "./consent.js";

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
// 答えは書いてある。尋ねたことは、権限が下りると background.js が消す。下りなければ画面に残る。
export function permit(name, level) {
  if (level !== "deny") chrome.permissions.request({ origins: originsOf(addressOf(name)) }).catch(() => {});
  assign(name, level);
}

// 決めていないサイトの扱いを変える。
export function welcome(level) {
  if (level !== "ask") chrome.permissions.request({ origins: EVERYWHERE }).catch(() => {});
  chrome.storage.local.set({ newcomer: level }).then(trim);
}

// 許可したのに、Chrome の権限がないサイトか。
export const lacking = async (name, level) => level !== "deny" && !(await chrome.permissions.contains({ origins: originsOf(addressOf(name)).slice(0, 1) }));
