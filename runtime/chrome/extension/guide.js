// ガイドカーソル（Content Script）。AI が説明や視線の誘導に使う、オレンジ色の光点。一番外側の文書にだけ、タブに 1 つ描く。
//
// 見せるだけで、ページには何もしない。動きは motion.js、要素の位置とユーザーのクリックは sights.js、描く場所は stage.js。受け付けと、拡張の側から消すことは guides.js。
// 姿は、始めてからの実時間だけから決める。裏のタブでは描かないが、時間はたち、戻ったときに今の姿になる。
const guide = (() => {
  const { edged, circle, WHITE, DOT, RING, PAD } = stage;
  const [ORANGE, AMBER] = ["255, 132, 24", "255, 186, 104"];
  const [APPEAR, TRAIL] = [150, 250];
  const THICK = 3; // 軌跡の太さ
  const BANDS = 40; // 軌跡の濃さの段

  let now = null; // { plan, trail, lifetime, started, sites, drawn: 最後に描いた姿 }
  let layer = null;
  const sheet = new OffscreenCanvas(1, 1); // 軌跡の下描き

  // performance.now() は、PC が休止している間は止まることがある。
  let shift = Date.now() - performance.now();
  function clock() {
    const real = Date.now() - performance.now();
    if (Math.abs(real - shift) > 1000) shift = real;
    return performance.now() + shift;
  }

  // --- 位置 ---

  // 省いた項目を標準の値で埋める。
  function fill({ space, ref, x, y, dx = 0, dy = 0 } = {}) {
    space ??= ref ? "element" : "viewport";
    const usual = space === "element" ? 0.5 : 0;
    return { space, ref, x: x ?? usual, y: y ?? usual, dx, dy };
  }

  // 場所の、表示範囲での今の点と、基準の大きさ。見えていなければ null。要素では、ずらす前の点（要素の外なら一番近い端）が隠れていないかを見る。
  function find({ space, ref, x, y, dx, dy }) {
    if (space === "element") {
      const { rect, area } = sights.of(ref) ?? {};
      const [right, down] = [x, y].map((part) => Math.min(Math.max(part, 0), 1));
      const shown = rect && inBox({ x: rect.x + rect.width * right, y: rect.y + rect.height * down }, { x: area.x - 1, y: area.y - 1, width: area.width + 2, height: area.height + 2 }); // 端の丸めの分だけ広げる。
      return shown ? { x: rect.x + rect.width * x + dx, y: rect.y + rect.height * y + dy, w: rect.width, h: rect.height } : null;
    }
    const [left, top] = space === "page" ? [scrollX, scrollY] : [0, 0];
    return { x: x - left + dx, y: y - top + dy, w: innerWidth, h: innerHeight };
  }

  // --- 受け付け ---

  // いくつも指定できるので、どの ref が使えないかも伝える。
  function own(ref) {
    try {
      return known(ref);
    } catch (error) {
      error.more.ref = ref;
      throw error;
    }
  }

  // 読めない指定なら、前の表示を残したまま断る。framed は枠の中の要素で、{ ref, index: 枠の番号 }。sites は、使うページと枠の URL
  function start({ id, anchor: given, animation, trail = TRAIL, lifetime, dismiss = given?.ref && { ref: given.ref }, framed, sites }) {
    const anchor = fill(given);
    const frames = animation?.frames?.map((frame) => ({ ...frame, ...fill(frame.ref || frame.space ? frame : { ...given, ...frame }) }));
    const plan = motion.plan(animation && { ...animation, frames }, anchor);
    const seats = [...new Set([given?.ref, dismiss?.ref, ...(frames ?? []).map(({ ref }) => ref)])].filter(Boolean).map((ref) => {
      const index = framed.find((each) => each.ref === ref)?.index;
      const el = index === undefined ? own(ref) : embedded(index);
      if (!el) throw new Refused("missing", { ref });
      return [ref, { el, framed: index !== undefined, dismiss: index === undefined && ref === dismiss?.ref }];
    });
    const area = dismiss && !dismiss.ref && dismiss;
    sights.begin(id, draw, area && (({ clientX, clientY }) => inBox({ x: clientX, y: clientY }, { ...find(fill(area)), width: area.width, height: area.height })));
    for (const [ref, seat] of seats) sights.sit(ref, seat);
    now = { plan, trail, lifetime: lifetime ?? Infinity, started: clock(), sites, drawn: "" };
    layer = stage.layer();
    stage.show(layer, true);
    return {};
  }

  // --- 描く ---

  // 今の姿を描き、次に描くまでの ms を返す。over なら片付ける。
  function draw(over = false) {
    if (over) {
      stage.leave(layer);
      return void ([now, layer] = [null, null]);
    }
    const { plan, trail, lifetime, started } = now;
    const elapsed = clock() - started;
    const last = plan.finish === "hide" ? Math.min(plan.to, lifetime) : lifetime;
    if (elapsed >= last) return void sights.end(sights.id);
    stage.keep();
    const size = 1 - (1 - Math.min(1, elapsed / APPEAR)) ** 3;
    const at = (time) => plan.at(time, find);
    const spot = at(elapsed);
    const moving = elapsed >= plan.from && elapsed < plan.to + trail;
    const drawn = JSON.stringify([moving, spot, size, devicePixelRatio, innerWidth, innerHeight]);
    if (moving || drawn !== now.drawn) {
      drawTrail(moving && trail ? motion.trail(at, elapsed, trail) : []);
      drawCore(spot, size);
      now.drawn = drawn;
    }
    return moving || size < 1 ? 0 : Math.max(1, Math.min(last, elapsed < plan.from ? plan.from : Infinity) - elapsed);
  }

  // 古いほど細く、薄い線。段ごとに濃さを変えるので、1 色ずつ別の Canvas（sheet）に描いてから重ねる。段の境や線の交わりで、濃さが足されたり縁が見えたりしないように。
  function drawTrail(lines) {
    const pen = stage.around(layer.wide, lines.flat(), THICK + 2);
    if (!pen) return;
    const { width: wide, height: high } = layer.wide;
    if (sheet.width !== wide || sheet.height !== high) Object.assign(sheet, { width: wide, height: high });
    const ink = sheet.getContext("2d");
    for (const [tone, more, part] of stage.edgesOf(ORANGE)) {
      ink.reset();
      ink.setTransform(pen.getTransform());
      ink.lineCap = ink.lineJoin = "round";
      for (const line of lines) {
        const length = Math.ceil(line.length / BANDS);
        for (let from = 0; from < line.length - 1; from += length) {
          const band = line.slice(from, from + length + 1);
          const fresh = 1 - band.at(-1).age;
          ink.beginPath();
          for (const { x, y } of band) ink.lineTo(x, y);
          ink.lineWidth = THICK * (0.4 + 0.6 * fresh) + more;
          ink.globalCompositeOperation = "destination-out";
          ink.strokeStyle = "#000";
          ink.stroke();
          ink.globalCompositeOperation = "source-over";
          ink.strokeStyle = `rgba(${tone}, ${part * (more ? fresh ** 2 : 0.95 * fresh)})`; // 縁は早めに薄くする。
          ink.stroke();
        }
      }
      pen.save();
      pen.resetTransform();
      pen.drawImage(sheet, 0, 0);
      pen.restore();
    }
  }

  function drawCore(spot, size) {
    if (!spot) return void (layer.core.style.display = "none");
    const pen = stage.fresh(layer.core, spot.x - PAD, spot.y - PAD, PAD * 2, PAD * 2);
    stage.shine(pen, spot, AMBER, size);
    circle(pen, spot, RING * size);
    edged(pen, AMBER, 1.5, size);
    circle(pen, spot, (DOT + 0.5) * size);
    edged(pen, WHITE, 1, size);
    pen.fillStyle = `rgb(${ORANGE})`;
    circle(pen, spot, DOT * size);
    pen.fill();
  }

  // 許可を確かめ直すとき（guides.js）に、使っているサイトを答える。
  chrome.runtime.onMessage.addListener(({ guided }, _, reply) => void (guided?.sites && parent === window && reply(now?.sites ?? [])));

  return { start };
})();

Object.assign(operations, {
  guide: guide.start,

  // 枠の中の文書と、途中の文書で、要素を追い始める。index があれば、要素はその番号の枠の中にある。
  perch({ id, ref, index, dismiss }) {
    const el = index === undefined ? known(ref) : embedded(index);
    if (!el) throw new Refused("missing");
    if (sights.id !== id) sights.begin(id);
    sights.sit(ref, { el, framed: index !== undefined, dismiss });
    return {};
  },
});
