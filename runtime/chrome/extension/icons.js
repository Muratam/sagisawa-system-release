// タブとサイトのアイコン。Chrome が手元に持つものだけを使い、サイトには取りに行かない。Web UI（manage.js）と拡張の画面（popup.js）で共通
import { addressOf, originsOf, siteOf } from "./consent.js";

// ページのアイコン（PNG の base64）。読めないか遅ければ null
export async function readIcon(page) {
  try {
    const query = new URLSearchParams({ pageUrl: page, size: "32" });
    const answer = await fetch(chrome.runtime.getURL(`/_favicon/?${query}`), { signal: AbortSignal.timeout(1000) });
    return btoa(String.fromCharCode(...new Uint8Array(await answer.arrayBuffer())));
  } catch {
    return null;
  }
}

// sites のうち、アイコンの分かるもの（{ site, icon }）。open は開いているタブ
export async function siteIcons(sites, open) {
  const blank = await readIcon("http://unknown.invalid/"); // 知らないサイトに返る、Chrome の既定の絵
  if (!blank) return [];
  const found = await Promise.all(sites.map(async (site) => {
    for (const page of pagesOf(site, open)) {
      const icon = await readIcon(page);
      if (icon && icon !== blank) return { site, icon };
    }
    return null;
  }));
  return found.filter(Boolean);
}

// サイトのアイコンを探すページ。Chrome は、知らないページには同じホストのほかのページの絵を返すので、開いていなくても見つかる。
// その絵はポートを区別しないので、ポートの付くサイトは、開いているタブだけから探す。
function pagesOf(site, open) {
  const address = addressOf(site);
  const tab = open.find(({ url, favIconUrl }) => favIconUrl && siteOf(url) === site);
  return [...(tab ? [tab.url] : []), ...(new URL(address).port ? [] : originsOf(address).map((origin) => origin.slice(0, -1)))];
}
