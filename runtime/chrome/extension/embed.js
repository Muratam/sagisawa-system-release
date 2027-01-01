// ページの中で、埋め込みの枠（iframe）を外側の文書から見る部分（Content Script）。page.js の後に入れ、同じ場所で動く。frames.js が呼ぶ。
//
// 枠の要素と中の文書は、window の中の何番目の枠か（index）で対応させる。shadow DOM の中の枠は番号に入らないので、-1 になる。
const indexOf = (view, outer = window) => Array.from({ length: outer.length }, (_, i) => i).find((i) => outer[i] === view) ?? -1;

function embedded(index) {
  const found = [];
  const visit = (root) => {
    for (const el of root.querySelectorAll("*")) {
      if (el instanceof HTMLIFrameElement && el.contentWindow && indexOf(el.contentWindow) === index) found.push(el);
      if (el.shadowRoot) visit(el.shadowRoot);
    }
  };
  visit(document);
  if (found.length > 1) throw new Refused("unframed");
  return found[0];
}

// 枠（el）の中の点を、この文書での点に直す関数
function outerPoint(el) {
  const { x, y, width } = el.getBoundingClientRect();
  const { paddingLeft, paddingTop } = getComputedStyle(el);
  const scale = width / el.offsetWidth;
  return (point) => ({ x: x + (el.clientLeft + parseFloat(paddingLeft) + point.x) * scale, y: y + (el.clientTop + parseFloat(paddingTop) + point.y) * scale });
}

// 枠の中の操作が何のためかを表す、外側の文。ダイアログの中ならその文、なければ枠のすぐ前の見出し。
function around(el) {
  const box = dialogOf(el);
  const before = [...document.querySelectorAll("h1, h2, h3, h4, h5, h6")].filter((each) => rendered(each) && each.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING).at(-1);
  return [maskText(document.title), labelOf(el) || el.title, box ? lines(box) : before && textOf(before)].map((text) => cut(text || "", 500)).filter(Boolean);
}

Object.assign(operations, {
  // ref の枠の番号と、書かれている行き先
  inner({ ref }) {
    const el = known(ref);
    if (!(el instanceof HTMLIFrameElement)) throw new Refused("not_frame", { target: describe(entryOf(el)) });
    return { index: indexOf(el.contentWindow), src: el.src };
  },

  // 中を操作する前に、枠が見えているかを確かめ、外側の文を集める。
  outer({ index }) {
    const el = embedded(index);
    if (!el) return { wait: "missing" };
    return rendered(el) ? { words: around(el) } : { wait: "hidden" };
  },

  // 本物の入力の前。枠の中の点（box）をこの文書での点に直す。キーなら、フォーカスがこの枠にあるかを確かめる。
  // この文書に届いた入力は、枠を外れたものなので捨てる。kind がなければ（乗せるだけ）見張らない。
  bring({ index, box, kind }) {
    const el = embedded(index);
    if (!el) return { wait: "missing" };
    let point = null;
    if (kind === "key") {
      if (focused() !== el) {
        el.focus({ preventScroll: true });
        return { wait: "focus" };
      }
    } else {
      const { x, y } = el.getBoundingClientRect();
      point = outerPoint(el)(box);
      const away = outside(point);
      const top = at(point);
      if (away || top !== el) {
        // 点を中央に出す。固定された物の下にあったのなら、これで押せる。もう動かなければ、本当に覆われている。
        scrollBy({ left: point.x - innerWidth / 2, top: point.y - innerHeight / 2, behavior: "instant" });
        const now = el.getBoundingClientRect();
        const still = now.x === x && now.y === y;
        if (still && !away) return { wait: "covered", ...(top && { by: describe(entryOf(top)) }) };
        if (still) el.scrollIntoView({ block: "center", inline: "center", behavior: "instant" });
        return { wait: "moving" };
      }
    }
    if (kind) guard(el, kind);
    return { box: point };
  },
});
