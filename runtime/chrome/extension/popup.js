// 拡張の画面の入口と、ヘッダ（状態・接続先・設定を開く歯車・「接続」か「停止」）と、今のタブのサイトの許可。ビルドした画面（dist/。ソースは webui/chrome/）が読み込めなくても止めたり拒否したりできるように、ここに置き、ヘッダはほかより先に用意する。
// 「接続」「停止」はユーザーの選択（storage.local の mode）を書くだけで、つなぐのも止めるのも background.js。サイトの許可は review.js に頼む。
const at = (id) => document.getElementById(id);
const PAUSE = 700; // 「停止」を続けて押しても、入れ替わった「接続」を押さないようにする時間（ms）
const NARROW = 64; // 接続先をこの幅（px）も出せなければ、「鷺沢システム」の文字を省く。

const button = at("switch");
let off = false; // 状態が分かるまでは「停止」
button.addEventListener("click", () => chrome.storage.local.set({ mode: off ? "on" : "off" }));

const fail = () => (at("broken").hidden = at("screen").querySelector("main") !== null);
addEventListener("error", fail); // 描く途中で失敗すると、React は画面を空にしてから、ここに知らせる。
import("./dist/popup.js").catch(fail);

const [{ readStatus }, { siteOf }, { inTurn }, { HOST }] = await Promise.all([import("./status.js"), import("./consent.js"), import("./turns.js"), import("./host.js")]);
const icons = import("./icons.js");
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

// Chrome は、ユーザーがアイコンを押したタブだけ取得させる。押されたかもしれないので、待っている配信（stream.js）に試し直させる。
chrome.runtime.sendMessage({ opened: true });

// --- 設定を開く歯車 ---

// この画面を開いている間だけ接続プログラムにつなぎ、Web UI のポートを聞く。ランタイムは通らないので、停止中でも届く。
const web = at("web");
let address = "";
web.addEventListener("click", async () => {
  const { profile } = await chrome.storage.local.get("profile"); // manage.js が決める、このプロファイルの印
  chrome.tabs.create({ url: `${address}?chrome=${profile}` }); // 形は webui/core/place.ts
});

function showWeb(port) {
  const found = Number.isInteger(port) && port > 0 && port <= 65535;
  address = found ? `http://localhost:${port}/` : "";
  web.hidden = !found;
  fit();
}
const line = chrome.runtime.connectNative(HOST);
line.onMessage.addListener(({ port }) => showWeb(port));
line.onDisconnect.addListener(() => {
  void chrome.runtime.lastError; // 接続プログラムが未登録か、前の版。
  showWeb(0);
});
line.postMessage({ web: 1 });

// --- 今のタブのサイトの許可 ---

const permit = at("permit");
let site = ""; // 今見せているサイト。選んだ許可は、必ずこのサイトに付ける。
let shown = null; // 今見せているタブ
permit.addEventListener("change", ({ target }) => target.id === "level" && chrome.runtime.sendMessage({ permit: { site, tab: shown, level: target.value || null } }));

const drawSite = () => inTurn("site", async () => {
  const [[tab], { sites }] = await Promise.all([chrome.tabs.query({ active: true, currentWindow: true }), chrome.storage.local.get({ sites: {} })]);
  const now = siteOf(tab?.url ?? "");
  shown = tab?.id ?? null;
  if (now !== site) {
    site = now;
    const [, scheme, domain] = /^(http:\/\/)?(.*)$/.exec(site);
    at("scheme").textContent = scheme ?? "";
    at("domain").textContent = domain;
    at("site").title = site;
    at("picture").hidden = true;
    at("level").replaceWith(at("level").cloneNode(true)); // 前のサイトのために開いていた一覧を閉じる。
  }
  at("level").value = sites[site] ?? "";
  permit.hidden = !site;
  drawIcon(site, tab); // 待たない。読めなくても、許可は選べる。
});

async function drawIcon(wanted, tab) {
  const [found] = wanted ? await (await icons).siteIcons([wanted], [tab]) : [];
  if (wanted !== site) return;
  at("picture").hidden = !found;
  if (found) at("picture").src = `data:image/png;base64,${found.icon}`;
}
chrome.storage.local.onChanged.addListener(({ sites }) => sites && drawSite());
chrome.tabs.onUpdated.addListener((_, { url, favIconUrl }) => (url || favIconUrl) && drawSite());
chrome.tabs.onActivated.addListener(drawSite);
drawSite();
