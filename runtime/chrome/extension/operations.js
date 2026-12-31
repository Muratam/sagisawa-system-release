// 操作の受け付け。ランタイムから届いた操作を、順番を待って実行し、応答の形にする。
import { history, noted } from "./acts.js";
import { browsing } from "./browsing.js";
import { files } from "./files.js";
import { handover } from "./handover.js";
import { pages } from "./pages.js";
import { tabs, turnOf } from "./tabs.js";
import { inTurn, reasonOf, Refused } from "./turns.js";
import { touchView } from "./viewport.js";

const OPERATIONS = { ...tabs, ...pages, ...files, ...handover, ...browsing, history };
const LIMIT = 25000; // 受け付けてから応答するまで。ランタイムが待つ時間（connection.py の _ANSWER）より短くする。

// 画面（dist/）が本体と同じ版か。本体だけが新しい間は、画面での答えを会話に届けられないことがあるので、番号を付けずに尋ね、届かないと伝える。
export const matched = () => fetch(chrome.runtime.getURL("dist/version.json")).then((found) => found.json()).then((version) => version === chrome.runtime.getManifest().version, () => false);

// 同じタブの操作は届いた順に行い、別のタブは並行できる。live は、操作が届いた接続がまだ続いているか。act があれば、状況を控える。request は、本人に尋ねるときの番号。
export function answer(message, live) {
  const { owner, operation, arguments: given, act, request } = message;
  const due = Date.now() + LIMIT;
  // 切断・緊急停止・時間切れの後に、待っていた操作を始めない。
  const check = async () => {
    const { mode } = await chrome.storage.local.get({ mode: "off" });
    if (mode !== "on" || !live()) throw new Refused("stopped");
    if (Date.now() > due) throw new Refused("late");
  };
  const run = async () => {
    try {
      await check();
      if (!Object.hasOwn(OPERATIONS, operation)) throw new Refused("unknown");
      touchView(owner, given.tab);
      return { result: await OPERATIONS[operation](owner, given, { check, due, request: request && (await matched()) ? request : undefined }) };
    } catch (error) {
      const { reason, more } = reasonOf(error);
      return { error: reason, more };
    }
  };
  // 履歴は、終わらない操作の後でも読めるように、順番を待たせない。
  const numbers = given.tabs ?? ("tab" in given ? [given.tab] : null);
  const key = operation === "history" ? operation : numbers ? numbers.map((number) => turnOf(owner, number)) : owner;
  return inTurn(key, () => (act ? noted(message, run) : run()));
}
