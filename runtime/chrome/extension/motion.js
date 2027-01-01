// ガイドカーソル（guide.js）の動き（Content Script）。時刻から位置を決める計算だけを行い、描画も、ページを読むこともしない。
//
// 項目の形と範囲は、ランタイム（runtime/chrome/guide.py）が確かめている。ここで断るのは、読んでみないと分からない数式とパスの誤りだけ。
const motion = (() => {
  // --- 加減速 ---

  const EASINGS = { linear: [0, 0, 1, 1], "ease-in": [0.42, 0, 1, 1], "ease-out": [0, 0, 0.58, 1], "ease-in-out": [0.42, 0, 0.58, 1] };

  // cubic-bezier。進み（0〜1）から、動きの割合を返す関数
  function ease(easing = "linear") {
    const [x1, y1, x2, y2] = EASINGS[easing] ?? easing;
    if (x1 === y1 && x2 === y2) return (part) => part;
    const at = (a, b, s) => 3 * a * s * (1 - s) ** 2 + 3 * b * s ** 2 * (1 - s) + s ** 3;
    return (part) => {
      if (part <= 0 || part >= 1) return part;
      let [low, high] = [0, 1];
      for (let i = 0; i < 24; i++) {
        const middle = (low + high) / 2;
        if (at(x1, x2, middle) < part) low = middle;
        else high = middle;
      }
      return at(y1, y2, low);
    };
  }

  // --- 数式 ---

  const COSTS = 100; // 1 つの数式の中の、数・変数・演算・関数の数
  const DEEP = 30; // かっこや符号の入れ子
  const CONSTANTS = { pi: Math.PI, e: Math.E };
  const VARIABLES = new Set(["t", "time", "n", "w", "h"]); // 進み（0〜1）、動き始めてからの ms、済んだ回数、基準の要素（なければ表示範囲）の幅と高さ
  const FUNCTIONS = { // 関数と、引数の数（min と max は 1〜8）
    sin: 1, cos: 1, tan: 1, asin: 1, acos: 1, atan: 1, atan2: 2, abs: 1, sqrt: 1, exp: 1, log: 1, floor: 1, ceil: 1, round: 1, pow: 2, clamp: 3, min: 0, max: 0,
  };
  const clamp = (value, low, high) => Math.min(Math.max(value, low), high);
  const POWER = 4;
  const SIGN = 3; // 符号は、べき乗より弱い。-2^2 は -4
  const OPERATORS = new Map([
    ["+", [1, (a, b) => a + b]], ["-", [1, (a, b) => a - b]], ["*", [2, (a, b) => a * b]], ["/", [2, (a, b) => a / b]], ["%", [2, (a, b) => a % b]],
    ["^", [POWER, (a, b) => a ** b]], ["**", [POWER, (a, b) => a ** b]],
  ]);

  // 数式を、変数（VARIABLES）の値から計算する関数にする。argument は、断るときに伝える項目の名前
  function formula(text, argument) {
    const tokens = [...text.matchAll(/(\d+\.?\d*(?:e[+-]?\d+)?|\.\d+(?:e[+-]?\d+)?)|([a-z]\w*)|(\*\*|\S)/gi)].map(({ index, 0: word, 1: number, 2: name }) => ({ index, word, number, name }));
    let [at, costs] = [0, 0];
    const fail = (token = tokens[at]) => new Refused("formula", { argument, position: (token?.index ?? text.length) + 1 });
    const take = (word) => tokens[at]?.word === word && Boolean(++at);
    const need = (word) => {
      if (!take(word)) throw fail();
    };
    const spend = () => {
      if (++costs > COSTS) throw new Refused("complex", { argument, limit: COSTS });
    };

    function value(deep) {
      if (deep > DEEP) throw new Refused("complex", { argument, limit: DEEP });
      const token = tokens[at++];
      if (!token) throw fail(token);
      spend();
      const { word, number, name } = token;
      if (number) return () => Number(number);
      if (name && Object.hasOwn(CONSTANTS, name)) return () => CONSTANTS[name];
      if (VARIABLES.has(name)) return (given) => given[name];
      if (name && Object.hasOwn(FUNCTIONS, name)) return calling(name, token, deep);
      if (word === "+") return expression(SIGN, deep + 1);
      if (word === "-") {
        const inner = expression(SIGN, deep + 1);
        return (given) => -inner(given);
      }
      if (word !== "(") throw fail(token);
      const inner = expression(0, deep + 1);
      need(")");
      return inner;
    }

    function calling(name, token, deep) {
      need("(");
      const inputs = [expression(0, deep + 1)];
      while (take(",")) inputs.push(expression(0, deep + 1));
      need(")");
      if (FUNCTIONS[name] ? inputs.length !== FUNCTIONS[name] : inputs.length > 8) throw fail(token);
      const work = name === "clamp" ? clamp : Math[name];
      return (given) => work(...inputs.map((input) => input(given)));
    }

    // least より強く結び付く演算だけを読む。
    function expression(least, deep) {
      let left = value(deep);
      for (;;) {
        const [strength, work] = OPERATORS.get(tokens[at]?.word) ?? [0];
        if (strength <= least) return left;
        at++;
        spend();
        const [before, right] = [left, expression(strength === POWER ? POWER - 1 : strength, deep + 1)]; // べき乗は右から
        left = (given) => work(before(given), right(given));
      }
    }

    const found = expression(0, 0);
    if (at < tokens.length) throw fail();
    return found;
  }

  // --- パス ---

  const LONGEST = 100_000; // 長さの合計（px）
  const NEEDS = { M: 2, L: 2, H: 1, V: 1, C: 6, S: 4, Q: 4, T: 2, A: 7, Z: 0 }; // 命令ごとの数値の数

  // SVG のパスを、進み（0〜1）から点を返す関数にする。長さで割るので、進みが一定なら速さも一定になる。
  // SVG の要素の getPointAtLength は、長いパスでは数十秒もページを止めるので使わない。
  function path(text) {
    const plain = text.trim().replace(/\s+/g, " ");
    if (!/^m[-+\d.,\seMLHVCSQTAZ]*$/i.test(plain) || !CSS.supports("offset-path", `path("${plain}")`)) throw new Refused("path"); // 書き方は Chrome が確かめる。
    const dots = []; // { x, y, far: 始めからの長さ }。途中の M では、同じ長さの点が 2 つ並ぶ。
    for (const { jump, x, y } of outline(plain)) dots.push({ x, y, far: (dots.at(-1)?.far ?? 0) + (jump ? 0 : Math.hypot(x - dots.at(-1).x, y - dots.at(-1).y)) });
    const length = dots.at(-1).far;
    if (!(length <= LONGEST)) throw new Refused("far", { limit: LONGEST, length: Math.round(length) });
    return (part) => {
      const goal = clamp(part, 0, 1) * length;
      let [low, high] = [0, dots.length - 1]; // goal を挟む 2 点まで狭める。
      while (high - low > 1) {
        const middle = (low + high) >> 1;
        if (dots[middle].far <= goal) low = middle;
        else high = middle;
      }
      const size = dots[high].far - dots[low].far;
      return size ? between(dots[low], dots[high], (goal - dots[low].far) / size) : dots[low];
    };
  }

  // 書き方を確かめたパスの上の点を、順に返す。曲線は、長さに合わせて細かく分ける。
  function* outline(text) {
    let [now, begun, control, before] = [{ x: 0, y: 0 }, null, null, ""];
    for (const [, letter, rest] of text.matchAll(/([mlhvcsqtaz])([^mlhvcsqtaz]*)/gi)) {
      let kind = letter.toUpperCase();
      const values = numbersOf(rest, kind);
      do {
        const given = values.splice(0, NEEDS[kind]);
        const base = letter < "a" ? { x: 0, y: 0 } : now; // 大文字は絶対、小文字は今の点から
        const point = (at) => ({ x: base.x + given[at], y: base.y + given[at + 1] });
        const mirror = (kinds) => (kinds.includes(before) ? { x: 2 * now.x - control.x, y: 2 * now.y - control.y } : now);
        const from = now;
        if (kind === "M") yield { jump: true, ...(begun = now = point(0)) };
        else if (kind === "Z") yield (now = begun);
        else if (kind === "H") yield (now = { x: base.x + given[0], y: now.y });
        else if (kind === "V") yield (now = { x: now.x, y: base.y + given[0] });
        else if (kind === "L") yield (now = point(0));
        else if (kind === "A") yield* split(arc(from, given, (now = point(5))));
        else if (kind === "C" || kind === "S") {
          const first = kind === "C" ? point(0) : mirror("CS");
          [control, now] = [point(NEEDS[kind] - 4), point(NEEDS[kind] - 2)];
          yield* split(cubic(from, first, control, now));
        } else {
          [control, now] = [kind === "Q" ? point(0) : mirror("QT"), point(NEEDS[kind] - 2)];
          yield* split(cubic(from, between(from, control, 2 / 3), between(now, control, 2 / 3), now));
        }
        before = kind;
        if (kind === "M") kind = "L"; // M に続く数値は、線になる。
      } while (values.length);
    }
  }

  // 円弧の 2 つの印は、「01」のように続けて書ける。
  function numbersOf(text, kind) {
    const found = [];
    for (let at = 0; ; ) {
      const flag = kind === "A" && [3, 4].includes(found.length % 7);
      const form = flag ? /[\s,]*([01])/y : /[\s,]*([-+]?(?:\d+\.?\d*|\.\d+)(?:e[-+]?\d+)?)/iy;
      form.lastIndex = at;
      const next = form.exec(text);
      if (!next) return found;
      found.push(Number(next[1]));
      at = form.lastIndex;
    }
  }

  function* split(at) {
    const rough = [0, 1, 2, 3].reduce((sum, i) => sum + Math.hypot(at((i + 1) / 4).x - at(i / 4).x, at((i + 1) / 4).y - at(i / 4).y), 0);
    const count = clamp(Math.ceil(rough / 4), 8, 100);
    for (let i = 1; i <= count; i++) yield at(i / count);
  }

  const cubic = (a, b, c, d) => (s) => {
    const mix = (key) => a[key] * (1 - s) ** 3 + 3 * b[key] * s * (1 - s) ** 2 + 3 * c[key] * s ** 2 * (1 - s) + d[key] * s ** 3;
    return { x: mix("x"), y: mix("y") };
  };

  // 円弧。両端の点から中心と角度を求める（SVG の仕様の B.2.4）。
  function arc(from, [width, height, tilt, large, sweep], to) {
    let [rx, ry] = [Math.abs(width), Math.abs(height)];
    if (!rx || !ry || (from.x === to.x && from.y === to.y)) return (s) => between(from, to, s);
    const [cos, sin] = [Math.cos((tilt * Math.PI) / 180), Math.sin((tilt * Math.PI) / 180)];
    const [dx, dy] = [(from.x - to.x) / 2, (from.y - to.y) / 2];
    const [x, y] = [cos * dx + sin * dy, cos * dy - sin * dx];
    const short = Math.max(1, Math.hypot(x / rx, y / ry)); // 届かない半径は、届くまで広げる。
    [rx, ry] = [rx * short, ry * short];
    const side = Math.sqrt(Math.max(0, 1 / ((x / rx) ** 2 + (y / ry) ** 2) - 1)) * (large === sweep ? -1 : 1);
    const [cx, cy] = [(side * rx * y) / ry, (-side * ry * x) / rx];
    const start = Math.atan2((y - cy) / ry, (x - cx) / rx);
    const turned = Math.atan2((-y - cy) / ry, (-x - cx) / rx) - start;
    const angle = sweep ? (turned < 0 ? turned + 2 * Math.PI : turned) : turned > 0 ? turned - 2 * Math.PI : turned;
    return (s) => {
      const [u, v] = [cx + rx * Math.cos(start + angle * s), cy + ry * Math.sin(start + angle * s)];
      return { x: cos * u - sin * v + (from.x + to.x) / 2, y: sin * u + cos * v + (from.y + to.y) / 2 };
    };
  }

  const between = (one, other, part) => ({ x: one.x + (other.x - one.x) * part, y: one.y + (other.y - one.y) * part });

  // --- 動き ---

  // 1 回の再生の中の位置を返す関数にする。場所（anchor など）の今の点は、find（{ x, y, w, h } か、見えていなければ null を返す）で調べる。
  const KINDS = {
    keyframes({ frames, easing }, duration) {
      const eases = frames.map((frame) => ease(frame.easing ?? easing));
      return ({ part }, find) => {
        const time = part * duration;
        const next = frames.findIndex((frame) => frame.time > time);
        if (next <= 0) return find(frames.at(next)); // 初めの前か、最後の後
        const [one, other] = [frames[next - 1], frames[next]];
        const done = eases[next - 1]((time - one.time) / (other.time - one.time));
        if (done === 0) return find(one);
        const [from, to] = [find(one), find(other)];
        return from && to && between(from, to, done);
      };
    },
    path({ path: text, easing }) {
      const [along, eased] = [path(text), ease(easing)];
      return ({ part }, find, anchor) => {
        const base = find(anchor);
        const { x, y } = along(eased(part));
        return base && { x: base.x + x, y: base.y + y };
      };
    },
    formula({ x, y, easing }) {
      const [right, down, eased] = [formula(x, "animation.x"), formula(y, "animation.y"), ease(easing)];
      return ({ part, time, n }, find, anchor) => {
        const base = find(anchor);
        if (!base) return null;
        const given = { t: eased(part), time, n, w: base.w, h: base.h };
        return { x: base.x + right(given), y: base.y + down(given) };
      };
    },
  };

  const FAR = 1_000_000; // これより遠い点と、計算できない点は描かない。
  const drawable = (point) => (point && Math.abs(point.x) < FAR && Math.abs(point.y) < FAR ? point : null);

  // 指定を読む。返すのは、始めからの ms から位置を返す関数（at）と、動いている間（from〜to）と、終わった後（finish）。frames の場所は、guide.js がそろえたもの。
  function plan(animation, anchor) {
    if (!animation) return { at: (_, find) => drawable(find(anchor)), from: 0, to: 0, finish: "hold" };
    const { type, frames, delay = 0, repeat = 1, direction = "normal", finish = "hold" } = animation;
    const duration = animation.duration ?? frames.at(-1).time;
    const times = repeat === "infinite" ? Infinity : repeat;
    const total = duration * times;
    const place = KINDS[type](animation, duration);
    const at = (elapsed, find) => {
      const passed = clamp(elapsed - delay, 0, total);
      const time = finish === "reset" && passed === total ? 0 : passed;
      const n = Math.min(Math.floor(time / duration), times - 1);
      const part = clamp(time / duration - n, 0, 1);
      const back = direction === "reverse" || (direction === "alternate" && n % 2 === 1);
      return drawable(place({ part: back ? 1 - part : part, time, n }, find, anchor));
    };
    return { at, from: delay, to: delay + total, finish };
  }

  // --- 軌跡 ---

  const MOST = 300; // 1 度に調べる点の数
  const CLOSE = 4; // これより近ければ、続いているとみなす（px）
  const far = (one, other) => Math.hypot(one.point.x - other.point.x, one.point.y - other.point.y);

  // now までの span の間に通った線の一覧。線は古い順の点で、age は古さ（0〜1）。覚えておかず、毎回 at から求めるので、長く動かしても増えない。
  // 調べる時刻をそろえて、線の形が描くたびに揺れないようにする。
  function trail(at, now, span) {
    const step = Math.max(span / MOST, 4);
    const start = Math.max(0, now - span);
    const times = [start];
    for (let time = (Math.floor(start / step) + 1) * step; time < now; time += step) times.push(time);
    const lines = [[]];
    let last = null;
    for (const time of [...times, now]) {
      const point = at(time);
      const mark = point && { time, point };
      const cut = last && mark && leap(at, last, mark);
      if (cut) {
        lines.at(-1).push(cut[0]);
        lines.push([cut[1]]);
      }
      if (mark) lines.at(-1).push(mark);
      else if (last) lines.push([]);
      last = mark;
    }
    return lines.filter((line) => line.length > 1).map((line) => line.map(({ time, point }) => ({ ...point, age: (now - time) / span })));
  }

  // one から other までの間に、瞬間移動した所があれば、その直前と直後。速く動いただけなら、間を詰めると近づく。
  function leap(at, one, other) {
    const first = far(one, other);
    if (first <= CLOSE) return null;
    for (let i = 0; i < 20; i++) {
      const time = (one.time + other.time) / 2;
      const middle = { time, point: at(time) };
      if (!middle.point) break;
      if (far(one, middle) > far(middle, other)) other = middle;
      else one = middle;
      if (far(one, other) <= first * 0.3) return null;
    }
    return [one, other];
  }

  return { plan, trail };
})();
