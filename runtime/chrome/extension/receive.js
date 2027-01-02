// ページの中で、渡されたファイルを入力欄かドロップ欄に入れる部分（Content Script）。page.js の後に入れ、同じ場所で動く。
const held = new Map(); // ハッシュ → { parts, size }。許可を得たファイルの中身

const bytesOf = (data) => Uint8Array.from(atob(data), (letter) => letter.charCodeAt(0));

function inputsIn(root) {
  const found = [];
  const visit = (node) => {
    if (node instanceof HTMLInputElement && node.type === "file") found.push(node);
    if (node.shadowRoot) visit(node.shadowRoot);
    for (const child of node.children) visit(child);
  };
  visit(root);
  return found;
}

function drag(el, type, files) {
  const dataTransfer = new DataTransfer();
  for (const file of files) dataTransfer.items.add(file);
  const { x, y } = place(el) ?? { x: 0, y: 0 };
  // ページが受け取ると決めたら preventDefault を呼ぶので、偽が返る。
  return !el.dispatchEvent(new DragEvent(type, { bubbles: true, cancelable: true, composed: true, clientX: x, clientY: y, dataTransfer }));
}

// ファイルを上に乗せてみて、受け取るか。渡す前なので、本物の名前と中身は見せない。
function droppable(el) {
  const blank = [new File([], "file")];
  drag(el, "dragenter", blank);
  const taken = drag(el, "dragover", blank);
  drag(el, "dragleave", blank);
  return taken;
}

// 指定した要素から、ファイルを受け取る入力欄を決める。要素自身か、その中か、ドロップ欄か、一番近い外側の順。
// ボタンは、押すと近くの隠れた入力欄を開くものが多く、ページ全体が誤ったドロップを止めているだけのこともあるので、近くの入力欄を先に見る。
function receiver(el, role) {
  const only = (inputs) => {
    if (inputs.length > 1) throw new Refused("ambiguous", choices(inputs.map(entryOf)));
    return { el: inputs[0], how: "input" };
  };
  const near = () => {
    for (let scope = el; scope; scope = scope.parentNode ?? scope.host) {
      const inputs = inputsIn(scope);
      if (inputs.length) return only(inputs);
    }
    return null;
  };
  const own = inputsIn(part(el));
  if (own.length) return only(own);
  const found = PRESSED.has(role) ? near() ?? (droppable(el) && { el, how: "drop" }) : droppable(el) ? { el, how: "drop" } : near();
  if (!found) throw new Refused("no_input");
  return found;
}

Object.assign(operations, {
  deliver(given) {
    const { entry, wait } = single(given);
    if (wait) return { wait };
    const { el, how } = receiver(entry.el, entry.role);
    if (disabled(el)) return { wait: "disabled" };
    if (how === "input" && given.files.length > 1 && !el.multiple) throw new Refused("single");
    const target = describe(entryOf(el));
    for (const hash of held.keys()) if (!given.files.some((file) => file.hash === hash)) held.delete(hash); // 前に頼まれて、入れなかったもの
    const sizes = new Map(given.files.map(({ hash, size }) => [hash, size])); // 中身が同じファイルは、1 度だけ運ぶ。
    const wanted = [...sizes].map(([hash, size]) => ({ hash, offset: held.get(hash)?.size ?? 0, size })).filter(({ offset, size }) => offset < size);
    const print = JSON.stringify(["upload", refOf(el), how, given.files.map(({ name, size, hash }) => [name, size, hash]), el.form?.getAttribute("action")]);
    if (print !== given.approved) {
      const files = given.files.map(({ name, size }) => ({ name, size }));
      return { important: { name: target.name ?? target.text ?? "", final: false, title: cut(maskText(document.title)), files, print }, ...(wanted.length && { wanted }) };
    }
    const files = given.files.map(({ name, type, hash }) => new File(held.get(hash)?.parts ?? [], name, { type }));
    held.clear();
    show("deliver", entry.el);
    if (how === "drop") {
      drag(el, "dragenter", files);
      drag(el, "dragover", files);
      if (!drag(el, "drop", files)) throw new Refused("uncertain");
      return { target, how };
    }
    const data = new DataTransfer();
    for (const file of files) data.items.add(file);
    el.files = data.files;
    el.dispatchEvent(new Event("input", { bubbles: true, composed: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    return { target, how };
  },

  discard() {
    held.clear();
    return {};
  },

  hold({ hash, offset, data }) {
    const file = held.get(hash) ?? { parts: [], size: 0 };
    if (file.size !== offset) throw new Error("offset");
    const bytes = bytesOf(data);
    held.set(hash, { parts: [...file.parts, bytes], size: offset + bytes.length });
    return {};
  },
});
