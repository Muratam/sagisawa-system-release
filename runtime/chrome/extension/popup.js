// 拡張の画面の入口と、ヘッダ（状態・接続先・「接続」か「停止」）。ビルドした画面（dist/。ソースは webui/chrome/）が読み込めなくても止められるように、ここに置き、ほかより先に用意する。
// 押されたら本人の選択（storage.local の mode）を書くだけで、つなぐのも止めるのも background.js。
const at = (id) => document.getElementById(id);
const PAUSE = 700; // 「停止」を続けて押しても、入れ替わった「接続」を押さないようにする時間（ms）
const NARROW = 64; // 接続先をこの幅（px）も出せなければ、「鷺沢システム」の文字を省く。

const button = at("switch");
let off = false; // 状態が分かるまでは「停止」
button.addEventListener("click", () => chrome.storage.local.set({ mode: off ? "on" : "off" }));

const fail = () => (at("broken").hidden = at("screen").querySelector("main") !== null);
addEventListener("error", fail); // 描く途中で失敗すると、React は画面を空にしてから、ここに知らせる。
import("./dist/popup.js").catch(fail);

const { readStatus } = await import("./status.js");
const text = (name) => chrome.i18n.getMessage(name);

function fit() {
  const [name, host] = [at("name"), at("host")];
  name.hidden = false;
  name.hidden = host.clientWidth < Math.min(host.scrollWidth, NARROW);
}

async function draw() {
  const { now, label, host } = await readStatus();
  at("state").dataset.now = now;
  at("state").textContent = label;
  at("host").textContent = at("host").title = host;
  if (off !== (now === "off")) {
    off = !off;
    button.textContent = text(off ? "connect" : "stop");
    button.toggleAttribute("data-connect", off);
    button.disabled = off;
    if (off) setTimeout(() => (button.disabled = false), PAUSE);
  }
  fit();
}
chrome.storage.onChanged.addListener(draw);
addEventListener("resize", fit);
draw();
