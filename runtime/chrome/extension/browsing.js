// 閲覧履歴の読み取り。ユーザーが許可したときだけ読む（consent.js の lookUp）。シークレットの分は、Chrome の履歴に残らない。
//
// Chrome の検索は、伏せる前の URL と照らすので、秘密の値を探り当てられる。いつも期間内の全部を受け取り、伏せ字にした後の題名と URL から探す。
import "./address.js";
import { lookUp } from "./consent.js";
import { whoIs } from "./tabs.js";
import { isoOf, Refused } from "./turns.js";

const EVERY = 1e6; // 省くと 100 件になる。
// Chrome は、1601 年 1 月 1 日 0 時（UTC）を終わりの指定なしとみなす。1970 年より前の履歴はないので、0 に上げても結果は変わらない。
const read = (startTime, endTime) => chrome.history.search({ text: "", startTime, endTime: Math.max(0, endTime), maxResults: EVERY });

const maskPage = ({ title, url }) => ({ title: maskText(title ?? ""), url: maskAddress(url) ?? "" });

function decoded(url) {
  try {
    return decodeURI(url);
  } catch {
    return url;
  }
}

// words をすべて含むか。大文字と小文字は区別しない。
function has({ title, url }, words) {
  const text = [title, url, decoded(url)].join("\n").toLowerCase();
  return words.every((word) => text.includes(word));
}

// host か、そのサブドメインか。
const within = (url, host) => `.${URL.parse(url)?.hostname}`.endsWith(`.${host}`);

// 続きの指定（cursor）は「何件目から-いつまで」。間に訪問が増えても、ずれないようにする。until と違っても cursor の方で読み、ユーザーにもそれを見せる。
// どちらもなければ end はなく、読むときまでの全部になる。
function placeOf(cursor, until) {
  const [offset, end] = cursor?.split("-").map(Number) ?? [0, until];
  return { offset, end };
}
const cut = (found, { offset, limit }, end) => ({ part: found.slice(offset, offset + limit), rest: { total: found.length, next: offset + limit < found.length ? `${offset + limit}-${end}` : null } });

const clock = (time) => (time === undefined ? "" : new Date(time).toLocaleString("ja-JP"));
const periodOf = (since, end) => (since ?? end) === undefined ? chrome.i18n.getMessage("lookup_all_time") : `${clock(since)}〜${clock(end)}`;
const rangeOf = ({ since, end, offset, limit }) => [["lookup_period", periodOf(since, end)], ["lookup_limit", String(limit)], ...(offset ? [["lookup_from", String(offset + 1)]] : [])];

export const browsing = {
  async browsing(owner, { query = "", domain, since, until, limit, cursor, who }, { request }) {
    const words = query.split(/\s+/).filter(Boolean);
    const host = domain && (URL.parse(`https://${domain}`)?.hostname ?? domain); // 日本語のドメインなどは、Chrome の履歴での形にする。
    const exact = { words, host, since, limit, ...placeOf(cursor, until) };
    const conditions = [...(words.length ? [["lookup_query", words.join(" ")]] : []), ...(host ? [["lookup_domain", host === domain ? host : `${domain}（${host}）`]] : []), ...rangeOf(exact)];
    await lookUp("browsing", exact, conditions, { owner, who: (await whoIs(owner)) || who, request });
    const { end = Date.now() } = exact;
    const lower = words.map((word) => word.toLowerCase());
    const found = (await read(since ?? 0, end)).filter((page) => (!host || within(page.url, host)) && has(maskPage(page), lower));
    const { part, rest } = cut(found, exact, end);
    return { pages: part.map((page) => ({ id: page.id, ...maskPage(page), last_visited_at: isoOf(page.lastVisitTime), visits: page.visitCount })), ...rest };
  },

  // id は browsing の項目のもの。URL は伏せ字で渡していることがあるので、番号から探し直す。
  async visits(owner, { id, limit, cursor, who }, { request }) {
    const exact = { id, limit, ...placeOf(cursor) };
    const find = async () => (await read(0, Date.now())).find((page) => page.id === id);
    // 尋ねる画面には、番号の指すページを出す。断りには入れないので、許可の前に会話へは伝わらない。
    const shown = async () => {
      const { title, url } = maskPage((await find()) ?? { url: "" });
      return [["lookup_title", title], ["lookup_url", url]];
    };
    await lookUp("visits", exact, [["lookup_id", id], ...rangeOf(exact)], { owner, who: (await whoIs(owner)) || who, request }, shown);
    const page = await find();
    if (!page) throw new Refused("no_page");
    const { end = Date.now() } = exact;
    const times = (await chrome.history.getVisits({ url: page.url })).map(({ visitTime }) => visitTime).filter((time) => time < end).sort((one, other) => other - one);
    const { part, rest } = cut(times, exact, end);
    return { id, ...maskPage(page), visited_at: part.map(isoOf), ...rest };
  },
};
