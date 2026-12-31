// 今の接続の状態と、それを示す拡張のアイコン。画面とアイコンの表示を、同じ判断にそろえる。
import { loadAsks } from "./consent.js";
import { inTurn } from "./turns.js";

const text = (name) => chrome.i18n.getMessage(name);

// now は messages.json の state_ に続く名前で、"connected" だけが接続中。
export async function readStatus() {
  const { mode } = await chrome.storage.local.get({ mode: "off" });
  const { state, stopped } = await chrome.storage.session.get({ state: {}, stopped: false });
  const halted = stopped || mode === "stopped" || mode === "released";
  const now = halted ? "stopped" : mode === "on" ? (state.state ?? "connecting") : "off";
  return { mode, state, halted, now, label: text(`state_${now}`) || text("state_connecting") };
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

// 本人に尋ねていることがあればその件数、なければ接続中のランプを出す。順番に、そのつど読み直して描くので、最後は必ず今の状態になる。
export const drawIcon = () =>
  inTurn("icon", async () => {
    const { now, label } = await readStatus();
    const count = (await loadAsks()).filter((ask) => !ask.answer).length;
    const { default_icon: icons } = chrome.runtime.getManifest().action;
    const connected = now === "connected";
    const look = { gray: !connected, lamp: connected && !count };
    const images = Object.entries(icons).map(async ([size, path]) => [size, await draw(Number(size), path, look)]);
    await chrome.action.setIcon({ imageData: Object.fromEntries(await Promise.all(images)) });
    await chrome.action.setBadgeBackgroundColor({ color: "#c5221f" });
    await chrome.action.setBadgeText({ text: count ? String(count) : "" });
    await chrome.action.setTitle({ title: `${text("name")}\n${label}` });
  });
