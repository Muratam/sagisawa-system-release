// ページの上に描く場所（Content Script）。AI の操作を示す印（glow.js）とガイドカーソル（guide.js）が、それぞれの Canvas を重ねて使う。
//
// ページより上（top layer）に 1 つだけ出す。ユーザーの入力は通り抜け、中はページから見えず、ページの CSS も効かない。撮影の間と印刷では、まとめて隠す。
const STAGE = "sagisawa-pointer"; // 描くために足す要素。ほかの部品（query、page.js の changed）は、これを数えない。

const stage = (() => {
  const [WHITE, NAVY] = ["255, 255, 255", "37, 43, 73"];
  const [DOT, RING, WAVE] = [3, 9, 20]; // カーソルの点・輪・波紋の半径
  const PAD = 48; // カーソルを描く Canvas の、中心から端まで
  const SHEET = `
    :host { all: initial !important; position: fixed !important; inset: 0 auto auto 0 !important; display: block !important; width: 0 !important; height: 0 !important;
      overflow: visible !important; pointer-events: none !important; contain: layout style !important; }
    :host::backdrop { display: none !important; }
    canvas { position: fixed; left: 0; top: 0; pointer-events: none; }
    div { transition: opacity 120ms; }
    @media print { :host { display: none !important; } }`;

  let made = null; // { host, all }

  function build() {
    const host = document.createElement(STAGE);
    host.popover = "manual";
    const root = host.attachShadow({ mode: "closed" });
    const sheet = new CSSStyleSheet();
    sheet.replaceSync(SHEET);
    root.adoptedStyleSheets = [sheet];
    const all = document.createElement("div");
    root.append(all);
    return { host, all };
  }

  // 使う側ごとの Canvas。core は wide より手前
  function layer() {
    const box = document.createElement("div");
    const [wide, core] = [document.createElement("canvas"), document.createElement("canvas")];
    box.append(wide, core);
    return { box, wide, core };
  }

  // 一番上に出す。後から開いたダイアログなどの上にも出るように、出し直す。
  function raise() {
    const { host } = made;
    if (!host.isConnected) document.documentElement.append(host);
    if (host.matches(":popover-open")) host.hidePopover();
    host.showPopover();
  }
  const again = () => {
    try {
      if (made) raise();
    } catch {} // 見せられなくても、ほかは続ける。
  };
  addEventListener("toggle", ({ target, newState }) => target !== made?.host && newState === "open" && again(), true);
  addEventListener("fullscreenchange", again, true);

  // under なら、ほかの印の下に重ねる。
  function show({ box }, under = false) {
    made ??= build();
    if (!box.parentNode) made.all[under ? "prepend" : "append"](box);
    raise();
  }

  function leave({ box }) {
    box.remove();
    if (!made || made.all.childElementCount) return;
    made.host.remove();
    made = null;
  }

  const keep = () => made.host.isConnected || raise(); // ページが文書を書き直した。

  // 撮る間だけ隠す。soft なら、撮る前に薄くし始める。配信の映像で急に消えないように。
  function hide(on, soft) {
    if (!made) return;
    made.all.style.opacity = on ? 0 : 1;
    made.all.style.visibility = on && !soft ? "hidden" : "visible";
  }

  // --- 描く ---

  // 大きさを合わせて消した Canvas に描く。zoom は、ページの html に掛かった拡大を打ち消す分。
  function fresh(canvas, left, top, width, height) {
    const ratio = devicePixelRatio;
    const zoom = made.host.currentCSSZoom ?? 1;
    const [w, h] = [Math.round(width * ratio), Math.round(height * ratio)];
    if (canvas.width !== w || canvas.height !== h) Object.assign(canvas, { width: w, height: h });
    Object.assign(canvas.style, { display: "block", width: `${width / zoom}px`, height: `${height / zoom}px`, transform: `translate(${left / zoom}px, ${top / zoom}px)` });
    const pen = canvas.getContext("2d");
    pen.setTransform(ratio, 0, 0, ratio, 0, 0);
    pen.clearRect(0, 0, width, height);
    pen.translate(-left, -top);
    pen.lineCap = pen.lineJoin = "round";
    return pen;
  }

  // points を囲み、edge だけ広げた所に描く。描く所だけの大きさの Canvas にして、大きな画面でも重くしない。画面に入らなければ null
  function around(canvas, points, edge) {
    let [left, top, right, bottom] = [Infinity, Infinity, -Infinity, -Infinity];
    for (const { x, y } of points) [left, top, right, bottom] = [Math.min(left, x), Math.min(top, y), Math.max(right, x), Math.max(bottom, y)];
    [left, top] = [Math.max(0, Math.floor(left - edge)), Math.max(0, Math.floor(top - edge))];
    [right, bottom] = [Math.min(innerWidth, Math.ceil(right + edge)), Math.min(innerHeight, Math.ceil(bottom + edge))];
    if (right > left && bottom > top) return fresh(canvas, left, top, right - left, bottom - top);
    canvas.style.display = "none";
    return null;
  }

  // 濃紺と白で縁取った線。明るい所でも暗い所でも見えるように。1 つずつは、色・足す太さ・濃さ
  const edgesOf = (color) => [[NAVY, 2.6, 0.65], [WHITE, 1, 0.85], [color, 0, 1]];
  function edged(pen, color, width, alpha) {
    for (const [tone, more, part] of edgesOf(color)) {
      pen.lineWidth = width + more;
      pen.strokeStyle = `rgba(${tone}, ${alpha * part})`;
      pen.stroke();
    }
  }
  function circle(pen, { x, y }, radius) {
    pen.beginPath();
    pen.arc(x, y, Math.max(0, radius), 0, Math.PI * 2);
  }

  // カーソルの周りのやわらかい光
  function shine(pen, spot, color, size) {
    const light = pen.createRadialGradient(spot.x, spot.y, 0, spot.x, spot.y, WAVE * 1.2 * size + 0.1);
    for (const [at, alpha] of [[0, 0.5], [0.4, 0.28], [1, 0]]) light.addColorStop(at, `rgba(${color}, ${alpha})`);
    pen.fillStyle = light;
    circle(pen, spot, WAVE * 1.2 * size);
    pen.fill();
  }

  return { layer, show, leave, keep, hide, fresh, around, edgesOf, edged, circle, shine, WHITE, NAVY, DOT, RING, WAVE, PAD };
})();
