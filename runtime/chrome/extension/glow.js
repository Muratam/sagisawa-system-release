// pointer.js が見せる操作を、ページの上に描く部分（Content Script）。タブに 1 つの円形のカーソルと、波紋・軌跡・対象の枠。
//
// 描く場所は stage.js。姿はどれも時刻だけから決める。描くのが止まっていた裏のタブや、遅れた端末でも、演出がたまらず、いつも今の姿になる。
// 大きさ・時間・色は、Windows アプリの配信に重ねるものとそろえている。片方だけ変えない。消え切るまでの時間は、runtime/streaming/events.py の _FADE ともそろえる。
const glow = (() => {
  const { edged, circle, WHITE, NAVY, DOT, RING, WAVE, PAD } = stage;
  const [CYAN, SKY, VIOLET] = ["71, 200, 230", "146, 194, 255", "139, 124, 255"];
  const SPLASH = 28; // 波紋の半径
  const [APPEAR, IDLE, WEAKEN, SHRINK] = [150, 5000, 300, 400];
  const [PERIOD, TRAIL, TAP, AGAIN, OUTLINE] = [2500, 250, 400, 150, 600]; // AGAIN は、ダブルクリックの 2 つ目の波紋まで
  const LONG = 140; // 軌跡の長さ。離れた所へ動いても、画面を横切る線にしない。

  // ripple は波紋の色と数。drag は、押したまま動かしている間。
  const ACTS = {
    click: { ripple: CYAN }, check: { ripple: CYAN }, double_click: { ripple: CYAN, twice: true }, triple_click: { ripple: CYAN, twice: true }, right_click: { ripple: VIOLET },
    hover: {}, select: {}, fill: {}, focus: {}, key: {}, deliver: {},
    grab: { drag: true }, pull: { drag: true }, drop: { ripple: CYAN }, cancel: {},
  };

  let cursor = null; // { mark, from: 動き始めた所, started, took, base: そのときの大きさ, touched: 操作が済む時刻, path: ドラッグでカーソルが通った点, held, tap: 押し始める時刻, twice }
  let outline = null; // { mark, since, base: そのときの濃さ }
  let ripples = []; // { mark, start, color }
  let layer = null; // stage.js の、この印の分。Canvas は wide と、カーソルだけの core。待つ間は小さい方だけを描き直す。
  let asked = 0;

  const part = (value) => Math.min(1, Math.max(0, value));
  const smooth = (value) => part(value) ** 2 * (3 - 2 * part(value));
  const out = (value) => 1 - (1 - part(value)) ** 3;

  // --- 時刻から決まる姿 ---

  const gone = (now) => !cursor || now - cursor.touched >= IDLE + WEAKEN + SHRINK;
  function sizeAt(now) {
    if (gone(now)) return 0;
    const grown = cursor.base + (1 - cursor.base) * out((now - cursor.started) / APPEAR);
    return grown * (1 - smooth((now - cursor.touched - IDLE - WEAKEN) / SHRINK));
  }
  function spotAt(now) {
    const { from, started, took, mark } = cursor;
    const goal = mark.now.point;
    const done = took ? smooth((now - started) / took) : 1;
    return goal && { x: from.x + (goal.x - from.x) * done, y: from.y + (goal.y - from.y) * done };
  }
  const outlineAt = (now) => (outline ? (outline.base + (1 - outline.base) * part((now - outline.since) / 80)) * (1 - smooth((now - outline.since - OUTLINE + 250) / 250)) : 0);
  // 押し込みの深さ（0〜1）
  const dip = (time) => (time < 0 ? 0 : smooth(time / 90) * (1 - smooth((time - 90) / 170)));
  function pressAt(now) {
    const { held, tap, twice, started, took } = cursor;
    if (held) return cursor.path.length > 1 ? 1 : smooth((now - started - took) / 90);
    return tap ? Math.max(dip(now - tap), twice ? dip(now - tap - AGAIN) : 0) : 0;
  }

  // --- 操作を受ける ---

  function begin(mark) {
    const now = performance.now();
    const { ripple, twice = false, drag = false } = ACTS[mark.act];
    if (mark.act === "cancel" && !cursor?.held) return;
    if (mark.now.rect) outline = { mark, since: now, base: outlineAt(now) };
    for (const each of ripples) each.start = Math.min(each.start, now); // 着く前に次の操作が来たら、すぐ出す。
    if (mark.now.point) steer(mark, now, ripple, twice, drag);
    else if (!gone(now)) cursor = { ...cursor, from: spotAt(now) ?? cursor.from, base: sizeAt(now), started: now, took: 0, touched: now };
    if (!cursor && !outline) return;
    layer ??= stage.layer();
    stage.show(layer);
    wake();
  }

  function steer(mark, now, ripple, twice, drag) {
    const goal = mark.now.point;
    const base = sizeAt(now);
    const from = (base && spotAt(now)) || goal; // 消えた後は、次の所に出る。
    const far = Math.hypot(goal.x - from.x, goal.y - from.y);
    const moving = cursor?.held && mark.act !== "grab";
    const took = !far ? 0 : moving ? 60 : 80 + 100 * part(far / 600);
    const passed = moving && now >= cursor.touched ? [from] : []; // つかむ所へ着く前の位置は、ドラッグの線に入れない。
    const path = mark.act === "grab" ? [goal] : moving && mark.act !== "cancel" ? [...cursor.path, ...passed] : null;
    cursor = { mark, from, base, started: now, took, touched: now + took, path, held: drag, tap: ripple ? now + took : 0, twice };
    if (ripple) for (const wait of twice ? [0, AGAIN] : [0]) ripples.push({ mark, start: now + took + wait, color: ripple });
  }

  const live = () => new Set([cursor, outline, ...ripples].filter(Boolean).map(({ mark }) => mark));
  const find = (id) => [...live()].find((mark) => mark.id === id);

  function clear() {
    cancelAnimationFrame(asked);
    if (layer) stage.leave(layer);
    [asked, layer, cursor, outline, ripples] = [0, null, null, null, []];
  }

  // --- 描く ---

  const wake = () => (asked ||= requestAnimationFrame(() => attempt(tick)));

  function tick() {
    asked = 0;
    const now = performance.now();
    for (const mark of live()) mark.now = where(mark);
    ripples = ripples.filter(({ start }) => now - start < TAP);
    if (outline && now - outline.since >= OUTLINE) outline = null;
    if (gone(now)) cursor = null;
    if (!cursor && !outline && !ripples.length) return clear();
    stage.keep();
    drawWide(now);
    drawCore(now);
    wake();
  }

  // 一時的なもの（枠・軌跡・波紋）。
  function drawWide(now) {
    const spot = cursor && spotAt(now);
    const ended = cursor ? (now - cursor.started - cursor.took) / TRAIL : 1;
    const path = spot && cursor.path && (cursor.held || ended < 1) ? [...cursor.path, spot] : [];
    const trail = spot && !path.length && cursor.took && ended < 1 ? [trailEnd(spot, now), spot] : [];
    const rect = outline?.mark.now.rect;
    const waves = ripples.filter(({ mark, start }) => now >= start && mark.now.point);
    const points = [...path, ...trail, ...waves.map(({ mark }) => mark.now.point), ...(rect ? [rect, { x: rect.x + rect.width, y: rect.y + rect.height }] : [])];
    const pen = stage.around(layer.wide, points, SPLASH + 4);
    if (!pen) return;
    if (rect) drawOutline(pen, rect, outlineAt(now));
    if (path.length) drawPath(pen, path, cursor.held ? 1 : 1 - part(ended));
    if (trail.length) drawTrail(pen, ...trail, 1 - part(ended));
    for (const { mark, start, color } of waves) {
      const done = (now - start) / TAP;
      circle(pen, mark.now.point, 6 + (SPLASH - 6) * out(done));
      edged(pen, color, 3 - 1.5 * done, 1 - smooth(done));
    }
  }

  function drawOutline(pen, { x, y, width, height }, alpha) {
    pen.beginPath();
    pen.roundRect(x - 3, y - 3, width + 6, height + 6, 7);
    pen.fillStyle = `rgba(${CYAN}, ${alpha * 0.1})`;
    pen.fill();
    edged(pen, CYAN, 1.5, alpha * 0.75);
  }

  // 軌跡の後ろの端。カーソルに遅れて追い付く。
  function trailEnd(head, now) {
    const { from, started, took, mark } = cursor;
    const goal = mark.now.point;
    const late = smooth((now - started) / (took + TRAIL));
    const tail = { x: from.x + (goal.x - from.x) * late, y: from.y + (goal.y - from.y) * late };
    const near = Math.min(1, LONG / (Math.hypot(head.x - tail.x, head.y - tail.y) || 1));
    return { x: head.x + (tail.x - head.x) * near, y: head.y + (tail.y - head.y) * near };
  }

  // 彗星の尾。後ろほど細く、薄い。
  function drawTrail(pen, tail, head, alpha) {
    const size = Math.hypot(head.x - tail.x, head.y - tail.y) || 1;
    const [dx, dy] = [(head.y - tail.y) / size, (tail.x - head.x) / size]; // 進む向きに垂直
    for (const [tone, half, part] of [[NAVY, 5, 0.25], [WHITE, 4, 0.5], [CYAN, 3, 0.95]]) {
      const shade = pen.createLinearGradient(tail.x, tail.y, head.x, head.y);
      shade.addColorStop(0, `rgba(${tone}, 0)`);
      shade.addColorStop(1, `rgba(${tone}, ${alpha * part})`);
      pen.fillStyle = shade;
      pen.beginPath();
      pen.moveTo(tail.x, tail.y);
      pen.lineTo(head.x + dx * half, head.y + dy * half);
      pen.lineTo(head.x - dx * half, head.y - dy * half);
      pen.fill();
    }
  }

  function drawPath(pen, points, alpha) {
    circle(pen, points[0], RING);
    edged(pen, SKY, 1.5, alpha * 0.6);
    pen.beginPath();
    for (const { x, y } of points) pen.lineTo(x, y);
    edged(pen, CYAN, 3, alpha * 0.85);
  }

  function drawCore(now) {
    const spot = cursor && spotAt(now);
    if (!spot) return void (layer.core.style.display = "none");
    const pen = stage.fresh(layer.core, spot.x - PAD, spot.y - PAD, PAD * 2, PAD * 2);
    const size = sizeAt(now);
    const press = pressAt(now);
    const calm = (1 - part((now - cursor.touched - IDLE) / WEAKEN)) * size; // 待つ間の波紋の強さ
    stage.shine(pen, spot, SKY, size);
    for (const shift of cursor.held ? [] : [0, 0.5]) {
      const done = (Math.max(0, now - cursor.touched) / PERIOD + shift) % 1;
      if (now - cursor.touched < PERIOD * (1 - shift) && shift) continue; // 2 つ目は、1 つ目が半分広がってから
      circle(pen, spot, RING + (WAVE - RING) * done);
      edged(pen, SKY, 1, calm * 0.6 * (1 - done) * part(done * 6));
    }
    const breath = Math.sin(((now - cursor.touched) / PERIOD) * Math.PI * 2) * 0.4;
    circle(pen, spot, (RING + breath) * (1 - 0.25 * press) * size);
    edged(pen, SKY, 1.5 + (cursor.held ? 1.5 * press : 0), size);
    circle(pen, spot, (DOT + 0.5) * (1 - 0.3 * press) * size);
    edged(pen, WHITE, 1, size);
    pen.fillStyle = `rgba(${CYAN}, 1)`;
    circle(pen, spot, DOT * (1 - 0.3 * press) * size);
    pen.fill();
  }

  return { begin, find, clear };
})();
