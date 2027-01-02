// AI が操作した所と種類を、ページの上に描いて見せる部分（Content Script）。page.js が操作するときに show を呼び、glow.js がページ自体（一番外側の文書）にだけ描く。
//
// 描くだけで、操作を待たせず、失敗しても何も起こさない。見せるのは page.js が動かした物だけなので、読み取りと撮影では出ない。
// 操作した要素を覚えておき、描くたびに測り直す。スクロールや大きさの変更でも、位置が合うように。
// 配信の様子（GET /streaming/events）のために、同じ操作を stream.js にも 1 度だけ知らせる。
// 枠の中の操作は、中の文書が自分の表示範囲での位置を測り、1 つ外側の文書へ順に伝える（frames.js が取り次ぐ）。外側は、枠の位置を足して同じことをする。
// glow.js の ACTS → GET /streaming/events の action（runtime/streaming/events.py）
const ACTIONS = {
  click: "click", check: "click", double_click: "double_click", triple_click: "double_click", right_click: "right_click", hover: "move", select: "move",
  fill: "input", focus: "input", key: "input", deliver: "input", grab: "drag_start", pull: "drag_move", drop: "drag_end", cancel: "drag_cancel",
};

const TRACKED = 6000; // 枠の中の位置を伝え続ける時間。カーソルが消えるまでより長くする。

let marks = []; // 枠の中で、外側へ伝えている操作。{ id, act, now: 今の位置 } と、box・spot（この文書の要素）か、frame・inner（中の枠と、そこから届いた位置）
let count = 0;
let tracking = false;

// act は glow.js の ACTS のどれか。el は枠で囲む要素、point は操作した点。分からなければ渡さない。
function show(act, el, point) {
  try {
    const dragging = act === "grab" || act === "pull"; // 動かしている間は、下にある物に付けない。
    const hit = point && at(point);
    const held = hit && el && !inside(hit, el) ? el : hit; // 覆われていても、操作した要素に付ける。
    begin({ id: `${serial}.${++count}`, act, box: el && tie(el), spot: point && (dragging ? { point } : tie(held, point)) });
  } catch {} // 見せられなくても、操作は続ける。
}

function begin(mark) {
  mark.now = where(mark);
  if (parent === window) {
    glow.begin(mark);
    return tell(mark);
  }
  mark.since = performance.now();
  marks = [...marks.slice(-3), mark];
  send(mark, { act: mark.act, index: indexOf(window, parent) });
  if (!tracking) track();
}

// 位置は、表示範囲の中の割合で伝える。配信の映像は、表示範囲の全体が写る。点がなければ、囲む範囲のうち見えている所の真ん中とする。
function tell({ act, now: { point, rect } }) {
  const seen = rect && overlap(rect, { x: 0, y: 0, width: innerWidth, height: innerHeight });
  const at = point ?? (seen && { x: seen.x + seen.width / 2, y: seen.y + seen.height / 2 });
  if (at) chrome.runtime.sendMessage({ acted: { action: ACTIONS[act], x: at.x / innerWidth, y: at.y / innerHeight } }).catch(() => {});
}

function send(mark, more) {
  mark.sent = JSON.stringify(mark.now);
  chrome.runtime.sendMessage({ pointed: { id: mark.id, ...mark.now, ...more } }).catch(() => {});
}

function track() {
  marks = marks.filter(({ since }) => performance.now() - since < TRACKED);
  tracking = marks.length > 0;
  for (const mark of marks) {
    mark.now = where(mark);
    if (JSON.stringify(mark.now) !== mark.sent) send(mark);
  }
  if (tracking) requestAnimationFrame(() => attempt(track));
}

function attempt(work) {
  try {
    work();
  } catch {
    tracking = false;
    marks = [];
    glow.clear();
  }
}

chrome.runtime.onMessage.addListener(({ pointed }) => pointed && attempt(() => {
  const { id, act, index, ...inner } = pointed;
  if (act) return begin({ id, act, frame: tie(embedded(index)), inner });
  const mark = parent === window ? glow.find(id) : marks.find((each) => each.id === id);
  if (mark) mark.inner = inner;
}));

addEventListener("pagehide", () => attempt(() => {
  marks = [];
  glow.clear();
}));

// --- 位置 ---

// el のはみ出した分を隠す、外側の要素。absolute と fixed は、位置の基準（offsetParent）より内側の枠では隠れない。top layer に出た物は、どの枠でも隠れない。
function* clipping(el) {
  for (let node = el; node && node !== document.body && node !== document.documentElement; ) {
    const { position, overflow } = getComputedStyle(node);
    if (node !== el && overflow !== "visible") yield node;
    if (node.matches(":modal, :popover-open")) return;
    node = /^(absolute|fixed)$/.test(position) ? node.offsetParent : (node.parentElement ?? node.getRootNode().host);
  }
}

// 要素に結び付ける。point は、要素の中の割合で覚える。
function tie(el, point) {
  const { x, y, width, height } = el.getBoundingClientRect();
  return { el, clips: [...clipping(el)], ...(point && { x: (point.x - x) / width, y: (point.y - y) / height }) };
}

const inBox = ({ x, y }, box) => x >= box.x && y >= box.y && x <= box.x + box.width && y <= box.y + box.height;

function overlap(one, other) {
  const [x, y] = [Math.max(one.x, other.x), Math.max(one.y, other.y)];
  const [width, height] = [Math.min(one.x + one.width, other.x + other.width) - x, Math.min(one.y + one.height, other.y + other.height) - y];
  return width > 0 && height > 0 ? { x, y, width, height } : null;
}

// この文書の表示範囲での、今の位置。rect は枠で囲む範囲、point は点で、隠れていれば null。要素がなくなったら、最後の位置のまま。
function where({ box, spot, frame, inner, now = {} }) {
  const view = { x: 0, y: 0, width: innerWidth, height: innerHeight };
  const edges = ({ clips }) => [...clips.map((node) => node.getBoundingClientRect()), ...(parent === window ? [] : [view])];
  const trim = (rect, tied) => edges(tied).reduce((left, edge) => left && overlap(left, edge), rect);
  const seen = (point, tied) => (edges(tied).every((edge) => inBox(point, edge)) ? point : null);
  const sizeOf = ({ el }) => {
    const rect = el.isConnected && el.getBoundingClientRect();
    return rect && rect.width && rect.height ? rect : null;
  };
  let { rect = null, point = null } = now;
  if (frame) {
    const size = sizeOf(frame);
    if (!size) return { rect, point };
    const out = outerPoint(frame.el);
    const [start, end] = inner.rect ? [out(inner.rect), out({ x: inner.rect.x + inner.rect.width, y: inner.rect.y + inner.rect.height })] : [];
    rect = start ? trim({ ...start, width: end.x - start.x, height: end.y - start.y }, frame) : null;
    point = inner.point && seen(out(inner.point), frame);
  }
  const [area, hit] = [box && sizeOf(box), spot?.el && sizeOf(spot)];
  if (area) rect = trim(area, box);
  if (hit) point = seen({ x: hit.x + hit.width * spot.x, y: hit.y + hit.height * spot.y }, spot);
  else if (spot?.point) ({ point } = spot);
  const round = (value) => Math.round(value * 10) / 10;
  return { rect: rect && { x: round(rect.x), y: round(rect.y), width: round(rect.width), height: round(rect.height) }, point: point && { x: round(point.x), y: round(point.y) } };
}
