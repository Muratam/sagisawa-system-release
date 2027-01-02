// ガイドカーソル（guide.js）が基準にする要素の、今の位置と、ユーザーのクリック（Content Script）。
//
// 要素のある文書が自分の表示範囲での位置を測る。枠の中なら、変わるたびに 1 つ外側の文書へ伝え（guides.js が取り次ぐ）、外側は枠の位置を足して同じことをする。
// 動いている間だけ描画に合わせて測り、落ち着いたら間隔を空ける。裏のタブでは描画と一緒に止まる。
const sights = (() => {
  const PACE = 200; // 落ち着いている間に測る間隔
  const CALM = 300; // 動かなくなってから、間隔を空けるまで

  let id = null; // 今のガイドカーソルの印
  let seats = new Map(); // ref → { el, framed: el が枠で、中の要素を指すか, inner: 枠の中から届いた位置, dismiss: クリックで消すか, clips, tied: clips を調べた時刻, now: 今の位置 }
  let draw = null; // 一番外側の文書で、測るたびに呼ぶ。次に呼ぶまでの ms（0 なら続けて）を返す。
  let [asked, timer, moved] = [0, 0, 0];

  const box = ({ x, y, width, height }) => ({ x, y, width, height });

  // 重なる範囲。離れていれば null。幅や高さのない要素もあるので、0 でもよい。
  function meet(one, other) {
    const [x, y] = [Math.max(one.x, other.x), Math.max(one.y, other.y)];
    const [width, height] = [Math.min(one.x + one.width, other.x + other.width) - x, Math.min(one.y + one.height, other.y + other.height) - y];
    return width >= 0 && height >= 0 ? { x, y, width, height } : null;
  }

  // 今の位置。rect は要素の範囲、area はそのうち外側の枠や一覧に隠れていない範囲（どちらも、見えていなければない）、gone はページからなくなったか
  function measure(seat, now) {
    const { el, framed, inner } = seat;
    if (!el.isConnected || inner?.gone) return { gone: true };
    if (!(now - seat.tied < PACE)) Object.assign(seat, { clips: [...clipping(el)], tied: now });
    if (!rendered(el) || (framed && !inner?.rect)) return {};
    let [rect, area] = [box(el.getBoundingClientRect()), null];
    if (framed) {
      const out = outerPoint(el);
      const outward = ({ x, y, width, height }) => {
        const [start, end] = [out({ x, y }), out({ x: x + width, y: y + height })];
        return { ...start, width: end.x - start.x, height: end.y - start.y };
      };
      [rect, area] = [outward(inner.rect), outward(inner.area)];
    }
    const edges = [...seat.clips.map((clip) => box(clip.getBoundingClientRect())), ...(parent === window ? [] : [{ x: 0, y: 0, width: innerWidth, height: innerHeight }])];
    area = edges.reduce((left, edge) => left && meet(left, edge), area ?? rect);
    const round = (found) => Object.fromEntries(Object.entries(found).map(([name, value]) => [name, Math.round(value * 10) / 10]));
    return area ? { rect: round(rect), area: round(area) } : {};
  }

  function turn() {
    asked = 0;
    if (!chrome.runtime?.id) return end(id); // 拡張が読み込み直され、もう操れない。
    const now = performance.now();
    for (const [ref, seat] of seats) {
      const found = measure(seat, now);
      if (JSON.stringify(found) === JSON.stringify(seat.now)) continue;
      seat.now = found;
      moved = now;
      if (!draw) tell({ sight: { ref, ...found } });
    }
    if ([...seats.values()].some((seat) => seat.now.gone)) return end(id);
    const wait = draw ? draw() : Infinity;
    if (!id) return;
    if (!wait || now - moved < CALM) wake();
    else timer = setTimeout(wake, Math.min(wait, PACE));
  }

  function wake() {
    clearTimeout(timer);
    asked ||= requestAnimationFrame(() => {
      try {
        turn();
      } catch {
        end(id); // 見せられなければ、消す。
      }
    });
  }

  const tell = (message) => chrome.runtime?.id && chrome.runtime.sendMessage({ guided: { id, ...message } }).catch(() => {});

  // ユーザーのマウスかタッチのクリックか。AI の合成のクリックは isTrusted が偽で、キーで押したときのクリックには pointerType がない。
  // デバッガー経由の AI のクリックはユーザーのものと見分けられないので、見張り（page.js の guard）の間は AI のものとみなす。
  const personal = (event) => event.isTrusted && event.pointerType && !watch;

  function clicked(event) {
    if (!personal(event)) return;
    const path = event.composedPath();
    const within = ({ el, dismiss }) => dismiss && path.some((node) => node === el || (node instanceof HTMLLabelElement && node.control === el));
    if ([...seats.values()].some(within) || dismissing?.(event)) end(id);
  }

  let dismissing = null; // 範囲で消すときの判定
  const heard = [["scroll", wake], ["resize", wake], ["click", clicked]];

  // 新しいガイドカーソルを始める。前のものは消える。
  function begin(given, drawing = null, dismissal = null) {
    end(id);
    [id, draw, dismissing] = [given, drawing, dismissal];
    for (const [type, hear] of heard) addEventListener(type, hear, { capture: true, passive: true });
    wake();
  }

  const sit = (ref, seat) => void seats.set(ref, { ...seat, now: null }); // 続けて呼べば、次の描画から追う。

  // gone の印のものを消す。ほかの文書にも知らせる。
  function end(gone) {
    if (!id || gone !== id) return;
    tell({ end: true });
    for (const [type, hear] of heard) removeEventListener(type, hear, { capture: true });
    cancelAnimationFrame(asked);
    clearTimeout(timer);
    const drawing = draw;
    [id, seats, draw, dismissing, asked, timer, moved] = [null, new Map(), null, null, 0, 0, 0];
    drawing?.(true);
  }

  chrome.runtime.onMessage.addListener(({ guided }) => {
    if (!guided || !id) return;
    if (guided.end) return end(guided.id ?? id);
    if (guided.id !== id || !guided.sight) return;
    const { ref, ...inner } = guided.sight;
    const seat = seats.get(ref);
    if (seat) seat.inner = inner;
    wake();
  });
  addEventListener("pagehide", () => end(id));

  return { begin, sit, end, of: (ref) => seats.get(ref)?.now, get id() { return id; } };
})();
