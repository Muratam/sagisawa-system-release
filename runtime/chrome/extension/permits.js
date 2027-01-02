// ユーザーが選んだ、サイトの段階と、一覧などの取得の扱い。書くのはここだけで、形は consent.js にある。
//
// 使うには Chrome の権限も要る。求められるのは、ユーザーが拡張の画面のボタンを押したときだけなので（grant）、離れた画面で許可しただけでは足りないことがある。足りないものは missingOf で分かる。
import { addressOf, EVERYWHERE, originsOf, permitted, readLookups } from "./consent.js";
import { inTurn } from "./turns.js";

const load = () => chrome.storage.local.get({ sites: {}, newcomer: "ask" });

// 1 つの項目だけを、読み直してから変える。同時に届いた、ほかの項目への変更を消さない。
const change = (work) => inTurn("permits", async () => {
  await work(await chrome.storage.local.get({ sites: {}, lookups: {} }));
  await trim();
});

// サイトの段階を変える。level がなければ、決めていない状態に戻す。
export const allowSite = (site, level) => change(({ sites }) => {
  const { [site]: _, ...others } = sites;
  return chrome.storage.local.set({ sites: level ? { ...others, [site]: level } : others });
});

// 決めていないサイトの扱いを変える。
export const allowNewcomer = (level) => change(() => chrome.storage.local.set({ newcomer: level }));

// 全タブ一覧（tabs）・閲覧履歴（history）・未割当のタブ（attach）の取得の扱いを変える。閲覧履歴の Chrome の権限は、やめるときに返す。
export const allowLookup = (name, choice) => change(async ({ lookups }) => {
  await chrome.storage.local.set({ lookups: { ...lookups, [name]: choice } });
  if (name === "history" && choice === "deny") await chrome.permissions.remove({ permissions: [name] });
});

// 許可していないサイトの、Chrome の権限を返す。
async function trim() {
  const { sites, newcomer } = await load();
  if (newcomer !== "ask") return;
  const needed = Object.keys(sites).filter((name) => sites[name] !== "deny").flatMap((name) => originsOf(addressOf(name)));
  const { origins } = await chrome.permissions.getAll();
  const extra = origins.filter((origin) => /^http/.test(origin) && !needed.includes(origin));
  if (extra.length) await chrome.permissions.remove({ origins: extra });
}

// 今の許可の全部。granted は、その段階に要る Chrome の権限があるか。
export async function readPermits() {
  const [{ sites, newcomer }, lookups] = await Promise.all([load(), readLookups()]);
  return {
    newcomer, newcomer_granted: newcomer === "ask" || (await chrome.permissions.contains({ origins: EVERYWHERE })),
    sites: await Promise.all(Object.entries(sites).sort().map(async ([site, level]) => ({ site, level, granted: level === "deny" || (await permitted(addressOf(site))) }))),
    lookups,
  };
}

// 許可したのに、Chrome の権限がないもの
export const missingOf = ({ newcomer_granted, sites, lookups: { history } }) => [
  ...(newcomer_granted ? [] : [{ kind: "default" }]),
  ...sites.filter(({ granted }) => !granted).map(({ site }) => ({ kind: "site", site })),
  ...(history.choice === "deny" || history.granted ? [] : [{ kind: "history" }]),
];

// 足りない権限を、まとめて 1 回で Chrome に求める。ボタンを押した処理の中で、何も待たずに呼ぶ。
export const grant = (missing) => chrome.permissions.request({
  origins: missing.flatMap(({ kind, site }) => (kind === "default" ? EVERYWHERE : kind === "site" ? originsOf(addressOf(site)) : [])),
  permissions: missing.some(({ kind }) => kind === "history") ? ["history"] : [],
});
