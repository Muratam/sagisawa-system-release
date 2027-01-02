// 操作の説明（instruction.js）の受け付けと、自動で開く条件と、消す条件。
//
// 説明はページに何も入れずに置くので、ダイアログで止まっているページにも置ける。ガイドカーソル（guides.js）とは別々に持ち、片方を変えても、もう片方には触れない。
import { granted } from "./consent.js";
import { clearInstruction, readInstruction, readInstructions, writeInstruction } from "./instruction.js";
import { enter } from "./pages.js";
import { own, places } from "./tabs.js";
import { inTurn } from "./turns.js";

const change = (work) => inTurn("instructions", work);

export const instructions = {
  async guide_instruction(owner, { tab, markdown }, turn) {
    if (markdown === null) {
      const { id } = await own(owner, tab); // 消すだけなら何も読まないので、移った先のサイトの許可は求めない。
      await change(() => clearInstruction(id));
      return { tab, ok: true };
    }
    const { tab: { id, url }, from } = await enter(owner, { tab }, turn, "read");
    await turn.check();
    await change(() => writeInstruction(id, { markdown, owner, who: from.who, origin: new URL(url).origin, pending: true })); // 同じ文面でも、置くたびに新しい説明として開く。
    try {
      await turn.check(); // 置く間に停止されていたら、消す。
    } catch (error) {
      await change(() => clearInstruction(id));
      throw error;
    }
    await recheckInstructions(); // 置く間に、移ったり渡されたりしたかもしれない。
    return { tab, ok: true };
  },
};

// --- 自動で開く ---

const AGAIN = 1000; // 説明のあるタブを表示したまま、ほかのアプリを使っている間に、戻ったかを見直す間隔（ms）
let timer;

// ユーザーが今見ているタブに、まだ開いていない説明があれば、拡張の画面を開く。説明か、見ているタブか、前面のウインドウが変わるたびに呼ぶ。
// 開けても開けなくても 1 度だけで、その後はバッジから読む。画面がもう開いていれば、中身は画面が自分で改める。
export async function presentInstruction() {
  const windowId = await change(async () => {
    const [{ id, focused, tabs }, popups] = await Promise.all([chrome.windows.getLastFocused({ populate: true }), chrome.runtime.getContexts({ contextTypes: ["POPUP"] })]);
    const tab = tabs.find(({ active }) => active).id;
    const found = await readInstruction(tab);
    if (!found?.pending) return null;
    if (!focused && !popups.length) { // 拡張の画面が開いている間も、ウインドウは前面でないことになる。
      clearTimeout(timer);
      timer = setTimeout(presentInstruction, AGAIN); // ほかのアプリから戻っても、Chrome は onFocusChanged を出さないことがある。
      return null;
    }
    await writeInstruction(tab, { ...found, pending: false });
    return focused ? id : null; // 前面なら、開いている画面は前にいたウインドウのもので、まだ閉じていないだけ。
  }).catch(() => null); // ウインドウが 1 つもない。
  if (windowId === null) return;
  try {
    await chrome.action.openPopup({ windowId });
  } catch {} // Chrome 126 にはない。ほかの拡張の画面が開いているときなども、開けない。
}

// --- 消す ---

// 停止と、ランタイムとの切断。Service Worker が休んだだけなら、切断の知らせ（onDisconnect）は届かず、起きてからつなぎ直すので、ここには来ない。
export const endInstructions = () => change(async () => Promise.all((await readInstructions()).map(({ tab }) => clearInstruction(tab))));

// 残してよいのは、置いた会話が今も担当していて、同じオリジンにいて、そのサイトを読む許可がある間だけ。何かが変わるたびに全部を見て決め直す。
// moved は、移ったタブと移った先 { tab, url }。すぐに元のオリジンへ戻っても気づけるように、そのタブだけは今の URL の代わりに使う。閉じたタブなら url は空
export const recheckInstructions = (moved = {}) => change(async () => {
  const all = await readInstructions();
  if (!all.length) return;
  const found = await places(all.map(({ tab }) => tab));
  await Promise.all(all.map(async ({ tab, owner, origin }) => {
    const mine = found.some(({ id, held }) => id === tab && held.some((each) => each.owner === owner));
    const url = tab === moved.tab ? moved.url : ((await chrome.tabs.get(tab).catch(() => null))?.url ?? "");
    if (!mine || URL.parse(url)?.origin !== origin || !(await granted(url, "read"))) await clearInstruction(tab);
  }));
});
