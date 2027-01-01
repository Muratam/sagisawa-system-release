// ページの中で、要素を見つけ、AI に渡す形にする部分（Content Script）。address.js・elements.js・page.js の順に、文書ごとに 1 度だけ入れる。
// 3 つは同じ場所で動き、最も外側の名前を共有する。ページの JavaScript からは見えない。
//
// ref は「文書ごとの英字 + 番号」。英字は二度と使い回さないので、ほかの文書の ref は必ず断れる。
const SHORT = 200;

const one = (text) => text.replace(/\s+/g, " ").trim();
const cut = (text, size = SHORT) => (text.length > size ? text.slice(0, size) + "…" : text);

const secret = (el) =>
  el instanceof HTMLInputElement && (el.type === "password" ||
    secretLabel([el.name, el.id, el.autocomplete, el.placeholder, el.ariaLabel, ...[...(el.labels ?? [])].map((label) => label.textContent)].join(" ")));

// 認証情報らしい値を伏せた URL。whole が偽なら、同じサイトではパスから後ろだけ。
function addressOf(value, whole) {
  const address = maskAddress(value, document.baseURI);
  return !whole && address.startsWith(location.origin + "/") ? address.slice(location.origin.length) : address;
}

// --- 役割と名前 ---

const FIELDS = new Set(["textbox", "searchbox", "combobox", "listbox", "spinbutton", "slider", "file"]);
const TOGGLES = new Set(["checkbox", "radio", "switch"]);
const PRESSED = new Set(["button", "link", "tab", "menuitem", "menuitemcheckbox", "menuitemradio", "option", "treeitem", "clickable"]);
const NAMED = new Set([...PRESSED, ...TOGGLES, "heading"]); // 中の文が名前になる。中の文を別に出さない。
const OTHERS = new Set(["img", "dialog", "alertdialog", "alert", "status", "iframe"]);
const operable = (role) => FIELDS.has(role) || TOGGLES.has(role) || PRESSED.has(role);
const INPUTS = { button: "button", submit: "button", reset: "button", image: "button", checkbox: "checkbox", radio: "radio", range: "slider", number: "spinbutton", search: "searchbox", file: "file", hidden: "" };

function roleOf(el) {
  const given = el.getAttribute("role")?.trim().split(/\s+/)[0];
  if (given && (NAMED.has(given) || FIELDS.has(given) || OTHERS.has(given))) return given;
  switch (el.tagName) {
    case "A": case "AREA": if (el.hasAttribute("href")) return "link"; break;
    case "BUTTON": case "SUMMARY": return "button";
    case "H1": case "H2": case "H3": case "H4": case "H5": case "H6": return "heading";
    case "TEXTAREA": return "textbox";
    case "SELECT": return el.multiple || el.size > 1 ? "listbox" : "combobox";
    case "INPUT": return INPUTS[el.type] ?? (el.list ? "combobox" : "textbox");
    case "IMG": return el.alt.trim() ? "img" : "";
    case "IFRAME": return "iframe";
    case "DIALOG": return "dialog";
    case "LABEL": return el.control && !rendered(el.control) ? roleOf(el.control) : ""; // 見えない部品の代わりに押すもの
  }
  if (el.isContentEditable && !el.parentElement?.isContentEditable) return "textbox";
  if (el.tagName === "LABEL" || el.tagName === "BODY" || el.tagName === "HTML") return "";
  // 役割の書かれていない押せるもの。推測なので、中に別の押せるものがある枠は除く。
  const pointed = () => el.parentElement && getComputedStyle(el).cursor === "pointer" && getComputedStyle(el.parentElement).cursor !== "pointer";
  const likely = el.hasAttribute("onclick") || (el.hasAttribute("tabindex") && el.tabIndex >= 0) || pointed();
  return likely && !el.querySelector("a[href], button, input, select, textarea") ? "clickable" : "";
}

// 状態と値を持つ部品。label が見えない部品の代わりなら、その部品。
const part = (el) => (el instanceof HTMLLabelElement && el.control) || el;

const rendered = (el) => el.checkVisibility({ visibilityProperty: true });
const inline = (style) => style.display.startsWith("inline") || style.display === "contents" || style.display === "ruby";
const SILENT = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE", "HEAD", "TEXTAREA", "SELECT", "INPUT", "IFRAME", "OBJECT", "VIDEO", "AUDIO", "CANVAS"]);

function children(el) {
  if (el.shadowRoot) return el.shadowRoot.childNodes;
  const given = el.tagName === "SLOT" ? el.assignedNodes({ flatten: true }) : [];
  return given.length ? given : el.childNodes;
}

// 描かれていなければ null。display: contents は箱がないので、中を見る。
function styleOf(el) {
  if (el.ariaHidden === "true" || el.inert) return null;
  const style = getComputedStyle(el);
  return style.display === "contents" || el.checkVisibility() ? style : null;
}

// 見えている文。whole が偽なら、同じ段落の中だけ（段落の区切りになる要素の中は見ない）。そのときは、別の項目に出るボタンや入力欄の文を除く。
// 押せるものの外に文があれば、plain が真。
function read(el, whole, found = { text: "", plain: false }, within = false) {
  for (const node of children(el)) {
    if (node.nodeType === Node.TEXT_NODE) {
      if (getComputedStyle(el).visibility !== "visible") continue;
      found.text += node.data.replace(/\s+/g, " ");
      if (!within && node.data.trim()) found.plain = true;
    } else if (node.nodeType === Node.ELEMENT_NODE) {
      if (node.tagName === "BR") found.text += "\n";
      const style = styleOf(node);
      if (!style) continue;
      if (node.tagName === "IMG") found.text += node.alt;
      if (SILENT.has(node.tagName)) continue;
      const flows = inline(style);
      if (!flows) found.text += style.display === "table-cell" ? "\t" : "\n";
      const role = roleOf(node);
      const apart = (operable(role) && role !== "link") || (node instanceof HTMLLabelElement && node.control);
      if (apart) found.text += " ";
      if (whole || (flows && !apart)) {
        const label = whole && !node.textContent.trim() && node.ariaLabel;
        if (label) found.text += label;
        read(node, whole, found, within || operable(role));
      }
      if (apart) found.text += " ";
      if (!flows) found.text += style.display === "table-cell" ? "\t" : "\n";
    }
  }
  return found;
}
const textOf = (el) => one(read(el, true).text);
const lines = (el) => read(el, true).text.split("\n").map(one).filter(Boolean).join("\n");

const labelOf = (el) => {
  const others = (el.getAttribute("aria-labelledby") ?? "").split(/\s+/).map((id) => id && el.getRootNode().getElementById?.(id)).filter(Boolean);
  return one(others.map((other) => other.textContent).join(" ")) || one(el.ariaLabel ?? "") || one([...(el.labels ?? [])].map(textOf).join(" "));
};

function nameOf(el, role) {
  const label = labelOf(el);
  if (label) return label;
  if (el instanceof HTMLInputElement && role === "button") return el.value || el.alt || el.title || { submit: "送信", reset: "リセット" }[el.type] || "";
  if (el instanceof HTMLImageElement) return el.alt;
  return (NAMED.has(role) && textOf(el)) || one(el.getAttribute("placeholder") || el.getAttribute("title") || (role === "iframe" ? el.name : "") || "");
}

// --- 一覧 ---

// 見えている要素を上から順に並べる。entry は { el, role, name } か、文だけの { el, role: "text", name }。
function walk(root, most = Infinity) {
  const entries = [];
  const visit = (el, named, covered) => {
    const style = styleOf(el);
    if (!style || entries.length >= most) return;
    const flows = inline(style);
    if (!flows) covered = false;
    const role = roleOf(el);
    if (role && style.visibility === "visible" && !(named && role === "heading")) {
      entries.push({ el, role, name: nameOf(el, role) });
      named ||= NAMED.has(role);
      if (FIELDS.has(role) && role !== "listbox" && (el.isContentEditable || !el.childElementCount)) return;
    }
    if (SILENT.has(el.tagName)) return;
    if (el instanceof HTMLLabelElement && el.control && rendered(el.control)) named = true; // 部品の名前として出る。
    if (!named && !covered) {
      const { text, plain } = read(el, false);
      if (plain) entries.push({ el, role: "text", name: one(text) });
      covered = true;
    }
    for (const child of children(el)) if (child.nodeType === Node.ELEMENT_NODE) visit(child, named, covered);
  };
  visit(root, false, false);
  return entries;
}

const refs = new Map(); // 番号 → { el: WeakRef, print }
const numbers = new WeakMap();
let serial = "";

function refOf(el) {
  let number = numbers.get(el);
  if (!number) {
    number = refs.size + 1;
    numbers.set(el, number);
    refs.set(number, { el: new WeakRef(el) });
  }
  return number;
}

// 一覧の中の要素なら、その行。長すぎるものは行とみなさない。
function rowOf(el) {
  const row = el.parentElement?.closest("li, tr, article, [role=row], [role=listitem]");
  return row && row.textContent.length < 2000 ? row : null;
}
const rowText = (el) => (rowOf(el) ? lines(rowOf(el)) : "");

// 同じ要素が別の物に使い回されたことに気づくための控え。行の中なら、行の文も含める。
function printOf({ el, role, name }) {
  return JSON.stringify([role, name, el.getAttribute("href"), rowText(el)]);
}

// AI に渡す形。空の項目は省く。渡したものを、後で ref で操作できる。
function describe(entry) {
  const { el, role, name } = entry;
  const number = refOf(el);
  refs.get(number).print = printOf(entry);
  const item = { ref: serial + number, role };
  if (role === "text") return { ...item, text: cut(name) };
  if (name) item.name = cut(name);
  const real = part(el);
  if (role === "heading") item.level = Number(el.getAttribute("aria-level") ?? el.tagName[1]) || undefined;
  if (role === "link" && el.href) item.href = cut(addressOf(String(el.href.baseVal ?? el.href)));
  if (role === "iframe") item.src = cut(addressOf(el.src));
  if (secret(real)) item.secret = true;
  else if (FIELDS.has(role)) {
    const value = real instanceof HTMLSelectElement ? [...real.selectedOptions].map((option) => one(option.text)).join(", ") : real.isContentEditable ? lines(real) : role === "file" ? "" : (real.value ?? real.ariaValueNow);
    if (value) item.value = cut(String(value));
  }
  if (TOGGLES.has(role)) item.checked = real.checked ?? real.ariaChecked === "true";
  if (disabled(real)) item.disabled = true;
  if (real.readOnly) item.readonly = true;
  for (const key of ["expanded", "selected", "pressed", "current"]) {
    const state = real.getAttribute(`aria-${key}`);
    if (state && (state !== "false" || key === "expanded")) item[key] = state === "true" ? true : state === "false" ? false : state;
  }
  return item;
}

const disabled = (el) => el.matches(":disabled") || el.closest("[aria-disabled=true]") !== null;

// --- 要素の指定 ---

class Refused extends Error {
  constructor(reason, more = {}) {
    super(reason);
    this.more = more;
  }
}

const KEYS = ["ref", "role", "name", "text", "label", "placeholder", "selector"];
const aimed = (given) => KEYS.some((key) => key in given);

function query(selector) {
  try {
    return [...document.querySelectorAll(selector)].filter((el) => el.localName !== STAGE);
  } catch {
    throw new Refused("selector");
  }
}

function known(ref) {
  const [, letters, number] = /^([a-z]+)([0-9]+)$/.exec(ref) ?? [];
  const el = letters === serial && refs.get(Number(number))?.el.deref();
  if (!el?.isConnected) throw new Refused("stale");
  return el;
}

const entryOf = (el) => {
  const role = roleOf(el);
  return { el, role: role || "text", name: role ? nameOf(el, role) : textOf(el) };
};

// 指定に合う要素の全部。指定は組み合わせられ、すべてに合うものを返す。文は、丸ごと同じものがあればそれだけ、なければ含むもの。
function seek(given) {
  if (given.ref) return [entryOf(known(given.ref))];
  const wanted = {
    name: (entry) => entry.role !== "text" && entry.name,
    text: (entry) => (FIELDS.has(entry.role) ? "" : entry.name),
    label: (entry) => (FIELDS.has(entry.role) || TOGGLES.has(entry.role)) && labelOf(part(entry.el)),
    placeholder: (entry) => entry.el.getAttribute("placeholder") || entry.el.getAttribute("aria-placeholder"),
  };
  let entries = given.selector ? query(given.selector).map(entryOf) : walk(document.body);
  if (given.role) entries = entries.filter((entry) => entry.role === given.role);
  const texts = Object.keys(wanted).filter((key) => key in given);
  const fits = (test) => entries.filter((entry) => texts.every((key) => test(one(wanted[key](entry) || "").toLowerCase(), one(given[key]).toLowerCase())));
  if (texts.length) {
    const same = fits((has, want) => has === want);
    entries = same.length ? same : fits((has, want) => has.includes(want));
  }
  if ("text" in given) entries = entries.filter(({ el }) => !entries.some((other) => other.el !== el && el.contains(other.el)));
  return entries;
}

// 範囲の指定。なければページ全体。
function scope(given) {
  if (!aimed(given)) return document.body;
  const entries = seek(given);
  if (!entries.length) throw new Refused("missing");
  if (entries.length > 1) throw new Refused("ambiguous", choices(entries));
  return entries[0].el;
}

const choices = (entries) => ({ total: entries.length, matches: entries.slice(0, 10).map(describe) });
