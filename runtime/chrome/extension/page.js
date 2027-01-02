// ページの中で動く操作（Content Script）。pages.js が page.run を呼ぶ。
//
// 待たない。まだできなければ { wait: 理由 }、断るなら { refused: 理由 } を返して何もしない。繰り返しは pages.js が決める。裏のタブでは、ページのタイマーと描画が止まるため。
// 要素を操作する関数は、探す・確かめる・操作するを 1 度の呼び出しで済ませる。間にページが変わって、別の要素に当たらないように。
const KEPT = 10; // 差分のために残す snapshot の数
const MOST = 5000; // snapshot に入れる要素の上限

// --- 操作の前の確認 ---

let last = []; // 前に確かめた要素と位置。動いている間は操作しない。

// 前に確かめたときから、動いていないか。
function steady(...spots) {
  const same = spots.length === last.length && spots.every((each, i) => each === last[i]);
  last = spots;
  return same;
}

const lifted = (el) => {
  for (let node = el; node; node = node.parentElement) if (operable(roleOf(node))) return node;
  return el;
};

// 指定に合う 1 つの要素。見えているものを優先する。まだなければ理由。
function single(given) {
  if (!aimed(given)) throw new Refused("target");
  const found = seek(given);
  const shown = found.filter(({ el }) => rendered(el));
  const entries = shown.length ? shown : found;
  if (!entries.length) return { wait: "missing" };
  if (entries.length > 1) throw new Refused("ambiguous", choices(entries));
  const [entry] = entries;
  if (given.ref && refs.get(numbers.get(entry.el)).print !== printOf(entry)) throw new Refused("changed", { target: describe(entry) });
  return { entry };
}

// 1 つに決まり、見えている要素と、指す点（box）。まだなら理由。
// 点は、x・y があれば要素の左上から、要素の指定もなければ表示範囲の左上から測る。なければ要素の中央。
// block は、画面の外にあるときの出し方。null なら動かさずに断る。lift なら、押せる物の中の部品を、その押せる物に替える。
function locate(given, { block = "center", lift = false } = {}) {
  const pointed = "x" in given || "y" in given;
  if (pointed && !("x" in given && "y" in given)) throw new Refused("point");
  if (!aimed(given)) {
    if (!pointed) throw new Refused("target");
    if (given.x >= innerWidth || given.y >= innerHeight) throw new Refused("point", { width: innerWidth, height: innerHeight });
    const hit = at(given);
    return hit ? { entry: entryOf(lifted(hit)), box: { x: given.x, y: given.y } } : { wait: "missing" };
  }
  let { entry, wait } = single(given);
  if (wait) return { wait };
  if (lift && !pointed && !framed(entry.el) && lifted(entry.el) !== entry.el) entry = entryOf(lifted(entry.el));
  const { el } = entry;
  let box = rendered(el) ? place(el, given) : null;
  if (!box) return { wait: "hidden" };
  if (outside(box)) {
    if (!block) throw new Refused("apart");
    el.scrollIntoView({ block, inline: block, behavior: "instant" });
    box = place(el, given);
    if (pointed && outside(box)) { // 画面より大きな要素の、端の方の点
      scrollBy({ left: box.x - innerWidth / 2, top: box.y - innerHeight / 2, behavior: "instant" });
      box = place(el, given);
    }
  }
  return { entry, box };
}

const outside = ({ x, y }) => x < 0 || y < 0 || x >= innerWidth || y >= innerHeight;

function clear(el, box) {
  const top = at(box);
  return Boolean(top) && (inside(top, el) || top.closest("label")?.control === el);
}

const visible = (spots) => spots.every(([el, given]) => clear(el, place(el, given)));

// spots（要素と指定の組）の点が、すべて見えて覆われない所を、中ほどから順に探して、box を動かす。なければ元の位置のまま。
function search(box, spots) {
  const root = box === document.scrollingElement;
  const [start, end] = root ? [0, innerHeight] : [box.getBoundingClientRect().top, box.getBoundingClientRect().bottom];
  const heights = spots.map(([el, given]) => place(el, given).y);
  const [low, high] = [Math.min(...heights), Math.max(...heights)];
  const before = box.scrollTop;
  const middle = before + (low + high - start - end) / 2;
  for (let step = 0; step <= (end - start - (high - low)) / 2; step += 10) {
    for (const top of [middle - step, middle + step]) {
      box.scrollTo({ top, behavior: "instant" });
      if (visible(spots)) return;
    }
  }
  box.scrollTo({ top: before, behavior: "instant" });
}

// 2 つの要素の点を、どちらも見える所に出す。片方ずつ中央に出すと、もう片方が外へ出るか固定された物に隠れて、行き来し続けることがある。
// 片方だけが入る枠（列ごとに動く一覧）は、その要素だけを見て動かし、両方が入る枠とページは、両方を見て動かす。
function fit(...pair) {
  const [mine, others] = pair.map(([el]) => [...outward(el)].filter(scrolls).concat(document.scrollingElement));
  for (const box of mine) if (!others.includes(box) && !visible([pair[0]])) search(box, [pair[0]]);
  for (const box of others) if (!mine.includes(box) && !visible([pair[1]])) search(box, [pair[1]]);
  for (const box of mine) if (others.includes(box) && !visible(pair)) search(box, pair);
}

// その点が、ほかの物に覆われていれば理由。reveal は、覆われない所へ画面を動かす関数。
function covered(el, box, given, reveal = aimed(given) && (() => center(el))) {
  if (clear(el, box)) return null;
  const top = at(box);
  if (reveal) {
    // 枠の外か、固定された物の下にあるなら、中央に出せば押せる。もう中央にあって動かなければ、本当に覆われている。
    reveal();
    const moved = place(el, given);
    if (moved && (moved.x !== box.x || moved.y !== box.y)) return { wait: "moving" };
  }
  return { wait: "covered", ...(top && { by: describe(entryOf(top)) }) };
}

const center = (el) => el.scrollIntoView({ block: "center", inline: "center", behavior: "instant" });

// 操作できる要素と点。まだなら理由。use は、押すなら "press"、乗せるだけなら "touch"。なければ、マウスを使わない操作。
function ready(given, use) {
  const found = locate(given, { lift: use === "press" });
  if (found.wait) return found;
  const { entry: { el }, box } = found;
  if (use !== "touch" && disabled(part(el))) return { wait: "disabled" };
  if (!steady(el, box.x, box.y)) return { wait: "moving" };
  return (use && covered(el, box, given)) || found;
}

function place(el, given = {}) {
  if ("x" in given) {
    const { x, y, width, height } = el.getBoundingClientRect(); // screenshot が写す範囲と同じ。
    if (given.x >= width || given.y >= height) throw new Refused("point", { width: Math.round(width), height: Math.round(height) });
    return { x: x + given.x, y: y + given.y };
  }
  const box = [...el.getClientRects()].find(({ width, height }) => width && height);
  return box && { x: box.x + box.width / 2, y: box.y + box.height / 2 };
}

function at({ x, y }) {
  let top = document.elementFromPoint(x, y);
  for (let next; (next = top?.shadowRoot?.elementFromPoint(x, y)) && next !== top; ) top = next;
  return top;
}

function inside(el, outer) {
  for (let node = el; node; node = node.parentNode ?? node.host) if (node === outer) return true;
  return false;
}

// 埋め込みの枠。中は別の文書で、サイトの許可も重要操作の判定も別なので、枠を指す入力は送らない。中の操作は、frames.js が中の文書に送る。
const framed = (el) => el instanceof HTMLIFrameElement || el instanceof HTMLObjectElement || el instanceof HTMLEmbedElement;

const enclosed = (el, more) => new Refused("frame", { target: describe(entryOf(el)), ...more });

function focused() {
  let el = document.activeElement;
  while (el?.shadowRoot?.activeElement) el = el.shadowRoot.activeElement;
  return el && el !== document.body ? el : null;
}

// --- 重要操作 ---

// 送信・購入・削除など、ユーザーに確かめる操作か。語と形で見るので、見逃すことも、余計に尋ねることもある。
const DEEDS = "送信|投稿|公開|購入|注文|決済|支払い?|申し?込み?|予約|確定|削除|解約|退会|送金|振込";
const ENGLISH = "submit|send|post|publish|buy|purchase|order|pay|check ?out|book|reserve|confirm|delete|remove|unsubscribe|deactivate";
const DEED = new RegExp(`${DEEDS}|\\b(${ENGLISH})\\b`, "i");
const LOOK = /履歴|一覧|検索|\b(history|search|status|details?)\b/i; // 見るだけのボタン
// 別のページを開くリンクは、「ホテル予約」のような案内が多いので、動作を表すものだけ。
const LINKED = new RegExp(`^(${DEEDS})$|(${DEEDS})(を?(確定|実行))?(する|します)$|^(${ENGLISH})( now| order)?$`, "i");
const FINAL = /削除|解約|退会|[ゴご][ミみ]箱|\b(delete|remove|unsubscribe|deactivate|trash)\b/i;
const YES = /^(ok|はい|yes|確認|確認する|続ける|続行|続行する|実行|実行する|continue|proceed)$/i;

const PRICE = /^[¥￥$€£]?\s*[0-9][0-9,.]*\s*円?$/; // 金額だけのボタン
let outer = []; // 枠の中なら、外側のページの文（embed.js の around）。「続ける」や「3,000 円」だけのボタンが、支払いなどのものかを見分ける。

const SHOWN = 30; // ユーザーに見せる項目の数。残りは数だけを出す。

const submits = (el) => (el instanceof HTMLButtonElement && el.type === "submit") || (el instanceof HTMLInputElement && /^(submit|image)$/.test(el.type));
const posts = (form, button) => (button?.getAttribute("formmethod") ?? form.getAttribute("method") ?? "").toLowerCase() === "post";

// 操作で送られる入力欄。フォームに属さない欄や、書き込める枠（contenteditable）も含む。
// el の入るフォーム・ダイアログ・行の中を集め、値のある欄がなければ、欄のある一番近い外側まで広げる。
function controlsOf(el, form) {
  const inner = (scope) => [...scope.querySelectorAll("input, textarea, select, [contenteditable]")].filter((field) => !field.parentElement?.isContentEditable);
  const found = new Set([el, ...(form?.elements ?? []), ...[form, dialogOf(el), rowOf(el)].filter(Boolean).flatMap(inner)]);
  for (let scope = el.parentElement; scope && ![...found].some(valueOf); scope = scope.parentElement) {
    for (const field of inner(scope)) if (field.type !== "hidden") found.add(field);
  }
  return [...found];
}

const dialogOf = (el) => el.closest("dialog, [role=dialog], [role=alertdialog]");

// 入力欄の値。欄でないか、空なら ""。秘密は、値があることだけ。
function valueOf(field) {
  if (field.isContentEditable) return lines(field);
  if (field.type === "hidden" || submits(field) || !/^(INPUT|TEXTAREA|SELECT)$/.test(field.tagName) || /^(button|reset)$/.test(field.type)) return "";
  if (/^(checkbox|radio)$/.test(field.type) && !field.checked) return "";
  if (secret(field)) return field.value && "***";
  return field instanceof HTMLSelectElement ? [...field.selectedOptions].map((option) => one(option.text)).join(", ") : field.value;
}

// ユーザーに見せる内容。print は、許可した後に変わっていないかを確かめるためのもので、画面に出さない隠れた値と送り先も含む。
function account(el, gesture, name, form, text) {
  const controls = controlsOf(el, form);
  const fields = controls.map((field) => ({ name: labelOf(field) || field.placeholder || field.name || "", value: valueOf(field), size: field.isContentEditable || field instanceof HTMLTextAreaElement ? 500 : SHORT })).filter(({ value }) => value);
  const hidden = controls.filter((field) => field.type === "hidden").map((field) => [field.name, field.value]);
  const goal = [el.getAttribute("href"), ...["formaction", "formmethod", "name", "value"].map((key) => submits(el) && el.getAttribute(key)), form?.getAttribute("action"), form?.getAttribute("method")];
  return {
    name: cut(name) || gesture, final: FINAL.test(name) || (YES.test(name) && FINAL.test(text)), title: cut(maskText(document.title)),
    fields: fields.slice(0, SHOWN).map((field) => ({ name: cut(field.name, 50), value: cut(field.value, field.size) })), omitted: Math.max(0, fields.length - SHOWN), text: cut(text, 500),
    print: JSON.stringify([gesture, refOf(el), name, fields, text, hidden, goal]),
  };
}

// 押すと動くもの。押した所を包む一番内側の部品と、クリックが届く外側のボタンなど。label なら結び付いた部品。なければ el 自身。
function pressed(el) {
  const found = [];
  for (let node = el; node; node = node.parentNode ?? node.host) {
    if (!(node instanceof Element)) continue;
    const role = roleOf(node);
    const outer = submits(node) || /^(button|link|menuitem|clickable)$/.test(role) || (node instanceof HTMLLabelElement && node.control);
    if (outer || (!found.length && operable(role))) found.push(part(node));
  }
  return found.length ? found : [el];
}

// 見るだけのリンクか。別のページか、ページの中の実在する場所へ移るだけのもの。「#」だけのリンクは、ページの JavaScript が動かすボタン。
function leads(el) {
  if (!/^https?:$/.test(el.protocol) || [...el.attributes].some(({ name }) => /^(onclick|data-(turbo-)?method)$/.test(name))) return false;
  const [page, place] = el.href.split("#");
  return page !== location.href.split("#")[0] || (place && [place, decoded(place)].some((id) => document.getElementById(id)));
}

function decoded(text) {
  try {
    return decodeURIComponent(text);
  } catch {
    return text; // 「#100%」のような、% の使い方が正しくないもの
  }
}

function judge(el, gesture) {
  const role = roleOf(el);
  if (!submits(el) && (FIELDS.has(role) || TOGGLES.has(role))) return null;
  const form = el.form ?? el.closest("form");
  const box = dialogOf(el);
  const shown = textOf(el);
  const label = nameOf(el, role || "clickable");
  const names = [label, shown].filter(Boolean); // 読み上げ用の名前と、見えている文が違うことがある。
  const moves = role === "link" && leads(el);
  const sent = submits(el) && el.form && posts(el.form, el);
  const named = names.some((name) => (moves ? LINKED.test(name) : DEED.test(name) && !LOOK.test(name)));
  const agreed = box && names.some((name) => YES.test(name)) && DEED.test(textOf(box));
  const name = label && shown && label !== shown ? `${label}（${shown}）` : label || shown;
  const vague = names.length ? names.some((each) => YES.test(each) || PRICE.test(each)) : submits(el) || role === "button";
  const guided = !moves && vague && outer.some((text) => DEED.test(text) && !LOOK.test(text));
  return sent || named || agreed || guided ? account(el, gesture, name, form, [box ? lines(box) : rowText(el), ...outer].filter(Boolean).join("\n")) : null;
}

const judgeAll = (el, gesture) => pressed(el).reduce((found, each) => found ?? judge(each, gesture), null);

// ドラッグ。押す物はクリックと同じに判定し、離す所は、近くの名前と短い文に決めた語があるかで判定する。
// 離すと何が起きるかはページにしか分からない。離す所を表す文が何もなければ、判定できないので尋ねる。
const learned = new Map(); // 指定 → 動かしている間に初めて出た、離す所の文。次に送られたときの判定に加える。
const dire = (text) => (DEED.test(text) && !LOOK.test(text)) || FINAL.test(text);
const termOf = (text) => (FINAL.exec(text) ?? DEED.exec(text))[0].toLowerCase();

// el の近くの、名前と短い文。中のボタンや入力欄の名前は、離す所を表さないので除く。source も入る大きな枠まで来たら止める。
// near は、source の入らない所の文だけ。source も入る枠の文は、ほかの項目の文かもしれないので、離す所を表すとは言えない。
function signs(el, source) {
  const [near, wide] = [[], []];
  for (let node = el; node instanceof Element && node !== document.body && node !== document.documentElement; node = node.parentElement ?? node.getRootNode().host) {
    const texts = walk(node, 50).filter((entry) => entry.el === node || !operable(entry.role)).map(({ name }) => name).filter(Boolean);
    const text = texts.join(" ");
    const short = text.length <= 60;
    const shared = inside(source, node);
    if (!short && shared) break;
    (shared ? wide : near).push(labelOf(node) || one(node.getAttribute("title") || node.getAttribute("alt") || ""), short ? text : texts[0]);
  }
  const tidy = (found) => [...new Set(found.filter(Boolean))];
  return { near: tidy(near), all: tidy([...near, ...wide]) };
}

function weighDrag(given, from, grabbed, under) {
  const key = JSON.stringify([given, given.to].map((each) => [...KEYS, "x", "y"].map((name) => each[name] ?? null)));
  const source = judgeAll(grabbed, "drag");
  const { near, all } = signs(under, grabbed);
  const deeds = [...all, ...(learned.get(key) ?? [])].filter(dire);
  // 同じ部品の中（地図や Canvas）、同じ種類の物どうし（並べ替え、地図の画像）、つまみは、文がなくてもよい。
  const alike = inside(under, grabbed) || inside(grabbed, under) || (grabbed.getAttribute("class") && under.tagName === grabbed.tagName && under.getAttribute("class") === grabbed.getAttribute("class"));
  const unknown = !near.length && !alike && !FIELDS.has(from.role);
  if (!source && !deeds.length && !unknown) return { key, deeds, important: null };
  const name = `${source?.name || cut(textOf(grabbed) || from.name, 50) || "drag"} → ${cut([...new Set(deeds)].filter((each, _, all) => !all.some((other) => other !== each && each.includes(other))).join("・") || near[0] || chrome.i18n.getMessage("drop_unknown"))}`;
  const box = dialogOf(grabbed);
  const important = account(grabbed, "drag", name, grabbed.closest("form"), box ? lines(box) : rowText(grabbed));
  return { key, deeds, important: { ...important, print: JSON.stringify([important.print, key]) } };
}

// gesture はキー。確かめなくてよければ null。
function weigh(el, gesture) {
  const held = gesture.split("+");
  const key = held.pop();
  if (key !== "Enter" && key !== "Space") return null;
  const forced = held.includes("Control") || held.includes("Meta");
  const typed = () => account(el, gesture, labelOf(el) || el.placeholder || "", el.form ?? el.closest("form"), "");
  if (el.isContentEditable || el instanceof HTMLTextAreaElement) {
    const quiet = key === "Space" || (held.includes("Shift") && !forced); // 改行
    return quiet ? null : typed();
  }
  if (el instanceof HTMLInputElement && !submits(el) && el.type !== "button") {
    if (key === "Space") return null;
    const button = el.form && [...el.form.elements].find((each) => submits(each) && !each.disabled);
    const sent = button ? judge(button, gesture) : el.form && posts(el.form) ? typed() : null;
    return sent ?? (forced ? typed() : null);
  }
  return (el === document.body ? null : judgeAll(el, gesture)) ?? (forced ? typed() : null);
}

// --- 本物の入力（chrome.debugger）の見張り ---

// ドラッグの動き。止めずに、見せる（pointer.js）ためだけに聞く。
const MOVES = ["pointermove", "dragover", "drop"];

// 狙った要素に届いた入力だけを通す。座標やフォーカスがずれて別の要素に届いたら、ページに渡さず捨てる。
let watch = null;
const TYPES = { mouse: ["pointerdown", "mousedown", "pointerup", "mouseup", "click", "dblclick"], key: ["keydown", "keypress", "keyup"], drag: ["pointerdown", "mousedown", "pointerup", "mouseup", "click"] };

// マウスなら、当たった物を押したときに動くものが el か。キーなら、el（null はどこにもフォーカスがない）が受けたか。
// ドラッグなら、押したのが el の中か。離す所は、離す前に carry で確かめる。
const reached = {
  mouse: (target, el) => pressed(target)[0] === el,
  key: (target, el) => (el ? target === el : target === document.body || target === document.documentElement),
  drag: (target, el, type) => !type.endsWith("down") || inside(target, el),
};

// told は、狙った所に届いた入力ごとに呼ぶ関数
function guard(el, kind, { gesture, approved } = {}, told = () => {}) {
  unguard();
  const seen = { hit: false, missed: false, cut: false, held: false, back: false };
  let closed = false; // 断った押下げの後は、離すまでの続きも、2 回目の押下げも通さない。
  // 乗せた後や、ダブルクリックの 1 回目の後に、重要操作に変わっていないか。
  const changed = (target, event) => {
    const first = event.type === "pointerdown" ? !seen.hit : event.detail < 2;
    const now = judgeAll(target, gesture);
    return now && !(approved && (first || now.print === approved));
  };
  const check = (event) => {
    if (!event.isTrusted) return;
    const target = event.composedPath()[0];
    const drop = (kind === "drag" || seen.back) && event.type.endsWith("click"); // 動かしただけのときと、取りやめるときは、押した物のクリックにしない。
    const fits = reached[kind](target, el, event.type);
    if (kind !== "key" && event.type.endsWith("down")) closed ||= !fits || (kind === "mouse" && changed(target, event));
    if (!drop && !closed && fits) {
      told(event, seen);
      seen.hit = true;
      if (kind === "mouse" || kind === "drag") seen.held = event.type.endsWith("down");
      return;
    }
    if (!drop) seen.missed = true;
    seen.cut ||= closed && seen.hit;
    event.preventDefault();
    event.stopImmediatePropagation();
  };
  const moved = (event) => event.isTrusted && seen.held && told(event, seen);
  const all = [...TYPES[kind].map((type) => [type, check]), ...(kind === "drag" ? MOVES : []).map((type) => [type, moved])];
  for (const [type, hear] of all) addEventListener(type, hear, true);
  watch = { seen, end: () => all.forEach(([type, hear]) => removeEventListener(type, hear, true)) };
}

function unguard() {
  const seen = watch?.seen ?? { hit: false, missed: false, cut: false };
  if (seen.back) Object.assign(seen, { hit: false, missed: true });
  watch?.end();
  watch = null;
  return seen;
}

// --- pages.js が呼ぶもの ---

const saved = new Map(); // revision → { key, items }
let revision = 0;

function slice(items, { offset = 0, limit }) {
  const end = offset + limit;
  return { shown: items.slice(offset, end), total: items.length, next: end < items.length ? end : null };
}

function difference(before, items) {
  const now = new Map(items.map((item) => [item.ref, item]));
  const old = new Map(before.map((item) => [item.ref, item]));
  const changed = [];
  for (const [ref, item] of now) {
    const was = old.get(ref);
    if (!was) continue;
    const keys = [...new Set([...Object.keys(was), ...Object.keys(item)])].filter((key) => was[key] !== item[key]);
    if (keys.length) changed.push({ ref, before: Object.fromEntries(keys.map((key) => [key, was[key] ?? null])), after: Object.fromEntries(keys.map((key) => [key, item[key] ?? null])) });
  }
  return { added: items.filter((item) => !old.has(item.ref)), changed, removed: before.filter((item) => !now.has(item.ref)).map((item) => item.ref) };
}

const ATTRIBUTES = new Set(["href", "src", "alt", "title", "datetime", "aria-label"]);

function pick(row, wanted) {
  const [, selector, attribute] = /^(.*?)(?:@([a-z-]+))?$/s.exec(wanted);
  if (attribute && !ATTRIBUTES.has(attribute)) throw new Refused("attribute");
  let el;
  try {
    el = selector.trim() ? row.querySelector(selector) : row;
  } catch {
    throw new Refused("selector");
  }
  if (!el) return null;
  if (!attribute) return cut(textOf(el), 1000) || null;
  const value = el.getAttribute(attribute);
  return value === null ? null : cut(attribute === "href" || attribute === "src" ? addressOf(value, true) : one(value), 2000);
}

function put(el, value) {
  el.focus();
  if (el.isContentEditable) {
    getSelection().selectAllChildren(el);
    if (value) document.execCommand("insertText", false, value);
    else document.execCommand("delete");
    return;
  }
  // ページが要素に付けた value の差し替え（React など）を通さずに書き、input で気づかせる。
  Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), "value").set.call(el, value);
  el.dispatchEvent(new InputEvent("input", { bubbles: true, composed: true, inputType: "insertReplacementText", data: value }));
  el.dispatchEvent(new Event("change", { bubbles: true }));
}

// --- 合成の入力 ---

// ページに、マウスの知らせを送る。偽なら、ページが既定の動きを止めた。
function fire(el, type, { x, y }, more = {}) {
  const Kind = /^(drag|drop)/.test(type) ? DragEvent : /^(pointer|contextmenu)/.test(type) ? PointerEvent : MouseEvent;
  const pointer = Kind === PointerEvent && { pointerId: 1, pointerType: "mouse", isPrimary: true };
  return el.dispatchEvent(new Kind(type, { bubbles: true, cancelable: true, composed: true, view: window, clientX: x, clientY: y, detail: 1, ...pointer, ...more }));
}

let over = null; // 合成の入力で、今マウスが乗っていることにしている要素

function* outward(el) {
  for (let node = el; node; node = node.parentNode ?? node.host) if (node instanceof Element) yield node;
}

// 乗せて、動かす。前に乗せた要素からは外れる。CSS の :hover は変わらない。
// grabbed は、押したままつかんでいる要素。ポインターを捕まえるつまみが多いので、ポインターの動きはそこへ送る。
function enter(el, point, more = {}, grabbed = el) {
  if (over !== el) {
    const [old, now] = [[...outward(over)], [...outward(el)]];
    const edge = { ...more, bubbles: false, cancelable: false };
    for (const kind of ["pointer", "mouse"]) {
      if (over?.isConnected) fire(over, kind + "out", point, { ...more, relatedTarget: el });
      for (const node of old) if (!now.includes(node)) fire(node, kind + "leave", point, { ...edge, relatedTarget: el });
      fire(el, kind + "over", point, { ...more, relatedTarget: over });
      for (const node of [...now].reverse()) if (!old.includes(node)) fire(node, kind + "enter", point, { ...edge, relatedTarget: over });
    }
    over = el;
  }
  fire(grabbed.isConnected ? grabbed : el, "pointermove", point, more);
  fire(el, "mousemove", point, more);
}

// フォーカスを移し、el かその中に移ったかを返す。中の欄へ渡す部品もある。
// 裏のタブでは、フォーカスは移ってもページに知らせが届かないので、代わりに送る。
function focusOn(el) {
  const before = focused();
  let told = false;
  const note = () => (told = true);
  addEventListener("focus", note, true);
  el.focus?.({ preventScroll: true });
  removeEventListener("focus", note, true);
  const now = focused();
  if (!told && now && now !== before) for (const type of ["focus", "focusin"]) now.dispatchEvent(new FocusEvent(type, { bubbles: type === "focusin", composed: true }));
  return inside(focused(), el) || document.activeElement === el;
}

// 押した所を包む、一番内側のフォーカスできる要素に、フォーカスを移す。
function settle(el) {
  for (const node of outward(el)) if (focusOn(node)) return;
}

// もう乗せてある要素を押して離す。count は何回目のクリックか。0 なら el.click() で押すので、位置は伝わらない。
function press(el, point, { right = false, count = 0 } = {}) {
  const button = { button: right ? 2 : 0, detail: count || 1 };
  const held = { ...button, buttons: right ? 2 : 1 };
  fire(el, "pointerdown", point, held);
  if (fire(el, "mousedown", point, held)) settle(el);
  fire(el, "pointerup", point, button);
  fire(el, "mouseup", point, button);
  if (right) fire(el, "contextmenu", point, button); // 本物の右クリックは、Chrome のメニューをユーザーの画面に出すので使わない。
  else if (el.click && !count) el.click();
  else fire(el, "click", point, button);
  if (count === 2) fire(el, "dblclick", point, button);
}

let once = null; // 続けて押すときの、1 回目に押した物

// 合成のドラッグ。grab でつかみ、pull で動かし、release で離す。間に時間を置くので、別々に呼ぶ。
let pulled = null; // { grabbed, box, item: HTML5 で動かす要素, data: 始まった HTML5 のドラッグの中身, under, taken: 離すと受け取られるか }

const HELD = { buttons: 1 };

function drop(point) {
  const { grabbed, box, item, data, under, taken } = pulled;
  const kept = point && (!data || taken);
  pulled = null;
  show(kept ? "drop" : "cancel", null, kept ? point : box);
  if (data) {
    if (under?.isConnected) fire(under, kept ? "drop" : "dragleave", point ?? box, { dataTransfer: data });
    fire(item, "dragend", point ?? box, { dataTransfer: data });
    return;
  }
  // 取りやめるなら、始めの所に戻して離す。動かしただけで押した物のクリックにならないように、click は送らない。
  const end = point ? at(point) ?? document.documentElement : grabbed;
  enter(end, point ?? box, HELD, grabbed);
  fire(grabbed.isConnected ? grabbed : end, "pointerup", point ?? box);
  fire(end, "mouseup", point ?? box);
}

// チェックの状態。どちらでもなければ "mixed"、チェックできる物でなければ null。
function markOf(el) {
  if (el instanceof HTMLInputElement && /^(checkbox|radio)$/.test(el.type)) return el.indeterminate ? "mixed" : el.checked;
  const mark = el.ariaChecked ?? el.ariaPressed ?? (TOGGLES.has(roleOf(el)) ? "false" : null);
  return mark === "mixed" ? mark : mark ? mark === "true" : null;
}

// マウスで押せない物。本物の入力では、指定した要素の中の別の物に当たることがあるので、当たる物も見る。
function refuse(el, hit) {
  for (const each of [el, hit]) if (framed(each)) throw enclosed(each);
  if (el instanceof HTMLSelectElement || hit instanceof HTMLSelectElement) throw new Refused("use_select");
  if (roleOf(el) === "file" || pressed(hit).some((each) => each.type === "file")) throw new Refused("file");
}

// drag の離す側（to）の理由だと分かるようにする。
function tagged(find) {
  try {
    const found = find();
    return found?.wait ? { ...found, argument: "to" } : found;
  } catch (error) {
    if (error instanceof Refused) error.more.argument = "to";
    throw error;
  }
}

let carried = null; // 動かしている間の、つかんだ物と、判定に使った文

// 本物の入力のドラッグで、届いた動きを見せる。
function traced({ type, clientX, clientY }, { held, back }) {
  const act = held ? (/up$|^drop$/.test(type) ? (back ? "cancel" : "drop") : "pull") : type.endsWith("down") ? "grab" : null;
  if (act) show(act, act === "grab" ? carried.chosen : null, { x: clientX, y: clientY });
}

const scrolls = (el) => el.scrollHeight > el.clientHeight + 1 && /auto|scroll/.test(getComputedStyle(el).overflowY);

// 縦に動かす対象。ページ自体が動かなければ、画面の中央にある、動かせる枠。
function scroller() {
  const root = document.scrollingElement ?? document.documentElement;
  if (root.scrollHeight > root.clientHeight + 1) return root;
  for (let el = at({ x: innerWidth / 2, y: innerHeight / 2 }); el; el = el.parentElement ?? el.getRootNode().host)
    if (scrolls(el)) return el;
  return root;
}

const heading = () => ({ title: cut(maskText(document.title)), url: addressOf(location.href, true) });

const operations = {
  snapshot(given) {
    const key = JSON.stringify([...KEYS.map((name) => given[name] ?? null), given.interactive === true]);
    const entries = walk(scope(given), MOST);
    const items = entries.filter(({ role }) => !given.interactive || operable(role)).map(describe);
    const newest = saved.get(revision);
    if (!newest || newest.key !== key || JSON.stringify(newest.items) !== JSON.stringify(items)) {
      saved.set(++revision, { key, items });
      saved.delete(revision - KEPT);
    }
    const head = { ...heading(), revision: `${serial}${revision}` };
    let full = null;
    if (given.since) {
      const [, letters, number] = /^([a-z]+)([0-9]+)$/.exec(given.since) ?? [];
      const before = letters === serial ? saved.get(Number(number)) : null;
      const found = before?.key === key && difference(before.items, items);
      if (found && found.added.length + found.changed.length + found.removed.length <= given.limit) return { ...head, diff: true, ...found };
      full = letters !== serial ? "page" : !before ? "old" : before.key !== key ? "options" : "large";
    }
    const { shown, total, next } = slice(items, given);
    return { ...head, diff: false, ...(full && { full }), elements: shown, total, next, ...(entries.length >= MOST && { cut: true }) };
  },

  text(given) {
    const all = lines(scope(given));
    const { shown, total, next } = slice(all, given);
    return { ...heading(), text: shown, total, next };
  },

  find(given) {
    if (!aimed(given)) throw new Refused("target");
    const { shown, total, next } = slice(seek(given), given);
    return { matches: shown.map((entry) => ({ ...describe(entry), visible: rendered(entry.el), enabled: !disabled(part(entry.el)) })), total, next };
  },

  extract(given) {
    const { shown, total, next } = slice(query(given.selector), given);
    return { items: shown.map((row) => Object.fromEntries(Object.entries(given.fields).map(([name, wanted]) => [name, pick(row, wanted)]))), total, next };
  },

  // 条件に合うか。
  check(given) {
    if (!aimed(given)) throw new Refused("target");
    let shown = [];
    try {
      shown = seek(given).filter(({ el }) => rendered(el));
    } catch (error) {
      if (given.until !== "hidden" || error.message !== "stale") throw error; // 消えた要素の ref
    }
    const met = given.until === "hidden" ? !shown.length : given.until === "enabled" ? shown.some(({ el }) => !disabled(part(el))) : shown.length > 0;
    return { met, ...(met && shown.length && { target: describe(shown[0]) }) };
  },

  quiet: () => ({ quiet: performance.now() - changed, complete: document.readyState === "complete" }),

  // real なら、本物の入力を送る点を決めるところまで。gesture は、ユーザーに尋ねるときの操作の名前。
  click(given) {
    const found = ready(given, "press");
    if (found.wait) return found;
    const { entry, box } = found;
    const { gesture, approved } = given;
    const hit = given.real || "x" in given ? at(box) : entry.el; // 点を指すときと本物の入力は、その点にある物に当たる。
    if (gesture !== "right_click") refuse(entry.el, hit);
    else for (const each of [entry.el, hit]) if (framed(each)) throw enclosed(each);
    const important = judgeAll(hit, gesture);
    if (important && important.print !== approved) return { important };
    const target = describe(entry);
    const chosen = aimed(given) ? entry.el : null; // 座標だけなら、対象を推測して囲まない。
    if (given.real) {
      guard(pressed(hit)[0], "mouse", given, ({ clientX, clientY }, { hit: before }) => before || show(gesture, chosen, { x: clientX, y: clientY }));
      return { target, box };
    }
    last = [];
    enter(hit, box);
    const now = judgeAll(hit, gesture); // 乗せると変わるボタンがある。
    if (now && now.print !== approved) return { important: now };
    once = { hit, box, gesture, approved };
    show(gesture, chosen, box);
    press(hit, box, { right: gesture === "right_click", count: given.count > 1 || "x" in given ? 1 : 0 });
    return { target };
  },

  // 続けて押すときの count 回目（2 から）。前の回でページが変わる間を置く。押した物が消えるか、重要操作に変わったら、押さない。
  again({ count }) {
    const { hit, box, gesture, approved } = once;
    const now = hit.isConnected && rendered(hit) ? judgeAll(hit, gesture) : { print: null };
    if (now && now.print !== approved) return { cut: true };
    press(hit, box, { count });
    return {};
  },

  hover(given) {
    const found = ready(given, "touch");
    if (found.wait) return found;
    for (const each of [found.entry.el, at(found.box)]) if (framed(each)) throw enclosed(each);
    show("hover", aimed(given) ? found.entry.el : null, found.box);
    if (!given.real) enter(at(found.box), found.box);
    return { target: describe(found.entry), box: found.box };
  },

  // チェックを checked の状態にする。もうその状態なら、押さずに same を返す。
  toggle(given) {
    const { wait, entry } = locate(given, { lift: true });
    if (wait) return { wait };
    const el = part(entry.el);
    const mark = markOf(el);
    if (mark === null) throw new Refused("not_check", { target: describe(entry) });
    if (mark === given.checked) return { target: describe(entry), same: true };
    if (!given.checked && (el.type === "radio" || /radio$/.test(roleOf(el)))) throw new Refused("radio", { target: describe(entry) });
    return operations.click(given);
  },

  // toggle で押した後の状態。押すと作り直される部品もあるので、なければ探し直す。
  marked({ ref, ...given }) {
    const old = refs.get(Number(/[0-9]+$/.exec(ref)[0])).el.deref();
    const entry = old?.isConnected ? entryOf(old) : aimed(given) ? seek(given)[0] : null;
    return { met: Boolean(entry) && markOf(part(entry.el)) === given.checked, target: entry && describe(entry) };
  },

  // つかむ点と離す点を決める。両方が、同時に画面に入っていなければならない。
  drag(given) {
    const { to } = given;
    const free = aimed(given) && aimed(to); // 表示範囲からの座標があれば、画面を動かすと別の所を指してしまう。
    const from = locate(given, { block: free ? "center" : null });
    if (from.wait) return from;
    const goal = tagged(() => locate(to, { block: free ? "nearest" : null }));
    if (goal.wait) return goal;
    if (free) from.box = place(from.entry.el, given); // 離す点を画面に入れると、動くことがある。
    if (!from.box || outside(from.box)) throw new Refused("apart");
    const { entry: { el }, box } = from;
    if (disabled(part(el))) return { wait: "disabled" };
    if (!steady(el, box.x, box.y, goal.entry.el, goal.box.x, goal.box.y)) return { wait: "moving" };
    const reveal = free && (() => fit([el, given], [goal.entry.el, to]));
    const over = covered(el, box, given, reveal) ?? tagged(() => covered(goal.entry.el, goal.box, to, reveal));
    if (over) return over;
    const [grabbed, under] = [at(box), at(goal.box)];
    refuse(el, grabbed);
    if (framed(under)) throw enclosed(under, { argument: "to" });
    if (!given.real && grabbed.type === "range") throw new Refused("slider");
    const { key, deeds, important } = weighDrag(given, from.entry, grabbed, under);
    if (important && important.print !== given.approved) return { important };
    last = [];
    // 動かす物。座標でつかむと el は入れ物のことがあるので、離す所を含まない物を選ぶ。
    const thing = [[...outward(grabbed)].find((node) => node.draggable), !("x" in given) && el, grabbed].find((node) => node && !inside(under, node));
    carried = { thing, grabbed, box, key, deeds, chosen: aimed(given) ? el : null };
    if (given.real) guard(el, "drag", {}, traced);
    return { target: describe(from.entry), to: describe(goal.entry), box, goal: goal.box };
  },

  // 離す直前に、離す所を確かめる。動かし始めてから出る「ここで削除」のような所があるため。偽なら離さない。
  carry(point) {
    const { thing, grabbed, key, deeds } = carried;
    // 動かしている物と、それを写してポインターに付けたもの（中の文が同じもの）は除く。thing がないのは、地図のように同じ物の中で動かすとき。
    const text = thing ? one(thing.textContent) : "";
    const own = (node) => {
      if (!thing) return node === grabbed;
      for (let each = node; each && text && !inside(thing, each) && each.textContent.length < text.length + 500; each = each.parentElement) if (one(each.textContent) === text) return true;
      return inside(node, thing);
    };
    const now = [...new Set([at(point), ...document.elementsFromPoint(point.x, point.y)])].filter((node) => node && !own(node));
    const fresh = now.filter((node) => !now.some((other) => other !== node && inside(other, node))).flatMap((node) => signs(node, grabbed).all).filter((word) => dire(word) && !deeds.some((deed) => termOf(deed) === termOf(word)));
    if (fresh.length) learned.set(key, [...new Set([...(learned.get(key) ?? []), ...fresh])]);
    const fine = !fresh.length && !framed(now[0]) && !watch?.seen.missed;
    if (watch && !fine) watch.seen.back = true; // 離さずに戻し、判定からやり直す。
    return { fine };
  },

  grab() {
    const { grabbed, box, chosen } = carried;
    show("grab", chosen, box);
    enter(grabbed, box);
    const plain = fire(grabbed, "pointerdown", box, HELD); // 止められたら、マウスの方の知らせは送らない。
    const free = !plain || fire(grabbed, "mousedown", box, HELD);
    if (free) settle(grabbed);
    pulled = { grabbed, box, item: free ? [...outward(grabbed)].find((node) => node.draggable) : null, data: null, under: null, taken: false };
    return {};
  },

  pull(point) {
    const { grabbed, item } = pulled;
    show("pull", null, point);
    const under = at(point) ?? document.documentElement;
    if (!pulled.data) {
      enter(under, point, HELD, grabbed);
      if (!item) return {};
      pulled.item = null; // 始めるのは 1 度だけ。ページが止めたら、マウスの動きだけで続ける。
      const data = new DataTransfer();
      const address = item.getAttribute("draggable") ? null : item.href ?? item.src;
      if (address) for (const type of ["text/uri-list", "text/plain"]) data.setData(type, address);
      if (!fire(item, "dragstart", point, { dataTransfer: data })) return {};
      Object.assign(pulled, { item, data });
      fire(grabbed, "pointercancel", point);
      return {};
    }
    const { data } = pulled;
    const more = { ...HELD, dataTransfer: data };
    fire(item, "drag", point, more);
    if (pulled.under !== under) {
      fire(under, "dragenter", point, more);
      if (pulled.under?.isConnected) fire(pulled.under, "dragleave", point, more);
      pulled.under = under;
    }
    pulled.taken = !fire(under, "dragover", point, more); // 合成の中身では dropEffect が変わらないので、見られない。
    return {};
  },

  // 離す所を確かめて、その場で離す。だめなら、元の所に戻す。
  release(point) {
    const { fine } = operations.carry(point);
    drop(fine ? point : null);
    return { fine };
  },

  fill(given) {
    const found = ready(given);
    if (found.wait) return found;
    const { entry } = found;
    const el = part(entry.el);
    if (!(el.isContentEditable || (FIELDS.has(entry.role) && "value" in el && !(el instanceof HTMLSelectElement) && entry.role !== "file")) || el.readOnly) throw new Refused("not_editable", { target: describe(entry) });
    if (secret(el)) throw new Refused("secret", { target: describe(entry) });
    last = [];
    show("fill", entry.el);
    put(el, given.value);
    return { target: describe(entry) };
  },

  select(given) {
    const found = ready(given);
    if (found.wait) return found;
    const { entry } = found;
    const el = part(entry.el);
    if (!(el instanceof HTMLSelectElement)) throw new Refused("not_select", { target: describe(entry) });
    const wanted = [given.option].flat();
    if (wanted.length > 1 && !el.multiple) throw new Refused("single");
    const options = [...el.options].filter((option) => !option.disabled);
    const chosen = wanted.map((text) => {
      const same = options.filter((option) => one(option.text) === one(text) || option.value === text);
      const fits = same.length ? same : options.filter((option) => one(option.text).includes(one(text)));
      if (fits.length !== 1) throw new Refused("option", { total: options.length, options: (fits.length ? fits : options).slice(0, 50).map((option) => cut(one(option.text))) });
      return fits[0];
    });
    last = [];
    show("select", entry.el, found.box);
    el.focus();
    for (const option of el.options) option.selected = chosen.includes(option);
    el.dispatchEvent(new Event("input", { bubbles: true, composed: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    return { target: describe(entry) };
  },

  focus(given) {
    const found = ready(given);
    if (found.wait) return found;
    const wanted = part(found.entry.el);
    if (framed(wanted)) throw enclosed(wanted);
    if (!focusOn(wanted)) throw new Refused("focus", { target: describe(found.entry) });
    show("focus", found.entry.el);
    return { target: describe(found.entry) };
  },

  // キーを受ける要素を決めて、フォーカスを合わせる。指定がなければ、今フォーカスのある要素。
  aim(given) {
    if (aimed(given)) {
      const found = operations.focus(given);
      if (found.wait) return found;
    }
    // 指定した要素ではなく、実際にキーを受ける要素で判定する。枠を指定すると、中の欄が受けることがある。
    const el = focused();
    if (framed(el)) throw enclosed(el);
    const important = weigh(el ?? document.body, given.key);
    if (important && important.print !== given.approved) return { important };
    guard(el, "key", {}, (_, { hit }) => hit || show("key", el));
    return { target: el && describe(entryOf(el)) };
  },

  landed: unguard,

  // 途中で止まった。合成のドラッグなら、ここで元に戻して離す。本物の入力なら、ページから見てまだ押したままかを返す。
  halt() {
    if (pulled) drop(null);
    if (watch) watch.seen.back = true;
    return { held: Boolean(watch?.seen.held) };
  },

  scroll(given) {
    if (aimed(given)) scope(given).scrollIntoView({ block: "center", behavior: "instant" });
    const box = scroller();
    const page = box.clientHeight * 0.9;
    const top = { up: box.scrollTop - page, down: box.scrollTop + page, top: 0, bottom: box.scrollHeight }[given.to];
    if (top !== undefined) box.scrollTo({ top, behavior: "instant" });
    return operations.position();
  },

  position() {
    const box = scroller();
    return { y: Math.round(box.scrollTop), height: box.scrollHeight, view: box.clientHeight, end: box.scrollTop + box.clientHeight >= box.scrollHeight - 1 };
  },

  // 撮る範囲（ページの左上からの CSS px）。shoot なら、この後に撮るので、操作を見せる表示を薄くし始める。
  frame(given) {
    if (given.shoot) stage.hide(true, true);
    const root = document.documentElement;
    const ratio = devicePixelRatio;
    if (aimed(given)) {
      const el = scope(given);
      el.scrollIntoView({ block: "nearest", behavior: "instant" });
      const box = el.getBoundingClientRect();
      if (!box.width || !box.height) throw new Refused("hidden");
      return { x: box.x + scrollX, y: box.y + scrollY, width: box.width, height: box.height, ratio };
    }
    if (given.full) return { x: 0, y: 0, width: root.scrollWidth, height: Math.max(root.scrollHeight, innerHeight), ratio };
    return { x: scrollX, y: scrollY, width: innerWidth, height: innerHeight, ratio, inside: true };
  },

  // 秘密の欄のうち、文字が見えているものを、撮る間だけ伏せる。操作を見せる表示も写さない。
  veil({ on }) {
    stage.hide(on);
    for (const el of on ? document.querySelectorAll("input") : veiled.splice(0)) {
      if (on && !(secret(el) && el.value)) continue;
      if (on) veiled.push(el);
      if (on) el.style.setProperty("-webkit-text-security", "disc", "important");
      else el.style.removeProperty("-webkit-text-security");
    }
    return {};
  },
};
const veiled = [];

let changed = performance.now();
// 操作を見せるために足した要素の出入りは、ページの変化に数えない。
const drawn = ({ type, addedNodes, removedNodes }) => type === "childList" && [...addedNodes, ...removedNodes].every(({ localName }) => localName === STAGE);
new MutationObserver((records) => records.every(drawn) || (changed = performance.now())).observe(document, { subtree: true, childList: true, attributes: true, characterData: true });

const page = {
  // 前の会話（owner）から渡されたページでは、ref・差分・運びかけのファイルを引き継がない。
  start(letters, owner) {
    serial = letters;
    page.owner = owner;
    saved.clear();
    operations.discard();
  },

  // due（時刻）を過ぎて届いた操作は始めない。ダイアログなどで止まっていたページが、後から動かないように。
  run(operation, given, due) {
    if (Date.now() > due) return { refused: "late" };
    if (given.outer) ({ outer } = given);
    try {
      return operations[operation](given);
    } catch (error) {
      if (error instanceof Refused) return { refused: error.message, ...error.more };
      return { refused: "failed", detail: String(error?.message ?? error) };
    }
  },
};
