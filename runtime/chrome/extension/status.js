// 今の接続の状態と、それを示す拡張のアイコン。画面とアイコンの表示を、同じ判断にそろえる。
import { loadAsks } from "./consent.js";
import { readInstructions } from "./instruction.js";
import { inTurn } from "./turns.js";

const [RED, ORANGE] = ["#c5221f", "#ff8418"]; // バッジの色。ORANGE は、ガイドカーソル（guide.js）と同じ

const text = (name) => chrome.i18n.getMessage(name);

// now は messages.json の state_ に続く名前で、ユーザーの画面にも同じ名前で伝える（manage.js）。"connected" だけが接続中。
// detail は、つながらない理由。host は接続先。outdated は、ランタイムが古くて管理できないこと。waiting は、ユーザーに尋ねていることの件数。
export async function readStatus() {
  const { mode } = await chrome.storage.local.get({ mode: "off" });
  const { state, manage } = await chrome.storage.session.get({ state: {}, manage: {} });
  const trying = ["connected", "busy"].includes(state.state) ? state.state : "connecting";
  const now = mode === "on" ? trying : "off";
  const waiting = (await loadAsks()).filter(({ answer }) => !answer).length;
  return { now, label: text(`state_${now}`), detail: (now === "connecting" && state.detail) || "", host: manage.host ?? state.host ?? "", outdated: manage.outdated ?? false, waiting };
}

// 接続中でなければ絵全体をグレーにする。元の絵は暗いので、色を抜いた上で明るい側に寄せる。ランプは、顔を避けて左下に白縁の緑の丸を重ねる。
async function draw(size, path, { gray, lamp }) {
  const image = await createImageBitmap(await (await fetch(chrome.runtime.getURL(path))).blob());
  const context = new OffscreenCanvas(size, size).getContext("2d");
  if (gray) context.filter = "grayscale(1) contrast(0.5) brightness(1.3)";
  context.drawImage(image, 0, 0, size, size);
  const outer = size * 0.22;
  for (const [radius, fill] of lamp ? [[outer, "#fff"], [outer - size / 16, "#1fb141"]] : []) {
    context.beginPath();
    context.arc(outer, size - outer, radius, 0, 2 * Math.PI);
    context.fillStyle = fill;
    context.fill();
  }
  return context.getImageData(0, 0, size, size);
}

// ユーザーに尋ねていることがあればその件数、なければ接続中のランプを出す。順番に、そのつど読み直して描くので、最後は必ず今の状態になる。
// 操作の説明があるタブでは、バッジをオレンジ色にする。件数があれば、色だけを変えて件数を出す。changed は、説明が変わったタブ
export const drawIcon = (changed = []) =>
  inTurn("icon", async () => {
    const { now, label, waiting } = await readStatus();
    const { default_icon: icons } = chrome.runtime.getManifest().action;
    const connected = now === "connected";
    const look = { gray: !connected, lamp: connected && !waiting };
    const images = Object.entries(icons).map(async ([size, path]) => [size, await draw(Number(size), path, look)]);
    await chrome.action.setIcon({ imageData: Object.fromEntries(await Promise.all(images)) });
    const count = waiting ? String(waiting) : "";
    await chrome.action.setBadgeBackgroundColor({ color: RED });
    await chrome.action.setBadgeText({ text: count });
    const instructed = (await readInstructions()).map(({ tab }) => tab);
    for (const tabId of new Set([...changed, ...instructed])) {
      const on = instructed.includes(tabId);
      const marked = [chrome.action.setBadgeBackgroundColor({ tabId, color: on ? ORANGE : RED }), chrome.action.setBadgeText({ tabId, text: on ? count || text("instruction_badge") : null })];
      await Promise.all(marked).catch(() => {}); // タブが閉じた。
    }
    await chrome.action.setTitle({ title: `${text("name")}\n${label}` });
  });
