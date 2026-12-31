// 拡張の画面の入口。緊急停止は、ビルドした画面（dist/。ソースは webui/chrome/）が読み込めなくても押せるように、ここに置き、ほかより先に用意する。
// 押されたら本人の選択（storage.local の mode）を書くだけで、止めるのは background.js。
const at = (id) => document.getElementById(id);
at("stop").addEventListener("click", () => chrome.storage.local.set({ mode: "stopped" }));

const fail = () => (at("broken").hidden = at("screen").innerText !== "");
addEventListener("error", fail); // 描く途中で失敗すると、React は画面を空にしてから、ここに知らせる。
import("./dist/popup.js").catch(fail);

const { readStatus } = await import("./status.js");
async function draw() {
  const { halted, label } = await readStatus();
  at("stop").toggleAttribute("data-halted", halted); // 止まっていても押せる。控えの状態が古いことがあるため。
  at("state").textContent = label;
}
chrome.storage.onChanged.addListener(draw);
draw();
