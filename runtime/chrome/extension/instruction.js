// 操作の説明の置き場所。会話がユーザーのために書いた Markdown を、タブごとに 1 つ持つ。受け付けと、消す条件は instruct.js にある。
//
// storage.session の instruction:<Chrome でのタブの番号> に { markdown, owner, who: ユーザーに見せる会話の名前, origin: 置いたときのページのオリジン, pending: まだ自動で開いていないか } を残す。
// Service Worker が休んでも残り、Chrome を終えるか拡張を読み込み直すと消える。タブごとに別の項目にして、拡張の画面からも、ほかの分を読み書きせずに消せるようにする。
const PREFIX = "instruction:";
const tabsIn = (found) => Object.keys(found).filter((name) => name.startsWith(PREFIX)).map((name) => Number(name.slice(PREFIX.length)));

export const readInstruction = async (tab) => (await chrome.storage.session.get(PREFIX + tab))[PREFIX + tab] ?? null;

export async function readInstructions() {
  const found = await chrome.storage.session.get();
  return tabsIn(found).map((tab) => ({ tab, ...found[PREFIX + tab] }));
}

export const writeInstruction = (tab, found) => chrome.storage.session.set({ [PREFIX + tab]: found });

export const clearInstruction = (tab) => chrome.storage.session.remove(PREFIX + tab);

// Chrome が、タブの番号を変えた。
export async function moveInstruction(from, to) {
  const found = await readInstruction(from);
  if (found) await Promise.all([writeInstruction(to, found), clearInstruction(from)]);
}

// storage.session の変化のうち、説明が変わったタブ
export const instructedIn = tabsIn;
