// 開発者向けの読み取り。コンソールのログと、エラー。
//
// Chrome は、今のページのログ（Runtime）と、Chrome 自身が出した知らせ（Log）を、読み込みの最初から直近の 1000 件ずつ持っていて、enable を送ると
// 全部を届け直す。読むたびに一瞬だけつなげば足りるので、拡張では溜めない。ページが移ると、Chrome が消す。
import "./address.js";
import { granted } from "./consent.js";
import { connected } from "./debug.js";
import { within } from "./turns.js";

const KEPT = 1000; // Chrome が残す件数
const LONG = 2000; // 1 件の文の長さ

const LEVELS = { error: "error", assert: "error", warning: "warning", info: "info", debug: "debug" }; // ほかは log
const KINDS = { network: "load", security: "security" }; // ほかは other

// ログの文を LONG 字までに切り、「名前=値」と「名前: 値」の秘密を伏せる。文の中の JSON も見る。
const secretKey = (name) => secretName(name) && !/^code$/i.test(name); // エラーの番号に多い code は、「名前: 値」では伏せない。
function maskLog(whole) {
  const text = whole.slice(0, LONG);
  const names = /(?<![\w-])([\w-]+)(?:\\*["'])?\s*([:=])(?!\s*\*\*\*)\s*/g;
  let masked = "";
  let done = 0;
  for (let found; (found = names.exec(text)); ) {
    const [, name, sign] = found;
    if (!(sign === "=" ? secretName(name) : secretKey(name))) continue;
    const end = endOf(text, names.lastIndex, sign === "=" ? /[\s&#;]/ : /(cookie|authorization)$/i.test(name) ? /\n/ : /[\s,;}\]]/);
    if (end === names.lastIndex) continue;
    masked += `${text.slice(done, names.lastIndex)}***`;
    done = names.lastIndex = end;
  }
  return masked + text.slice(done) + (whole.length > LONG ? "…" : "");
}

// at から始まる値の終わり。stop の字の手前までで、引用符と括弧の中は、閉じる所までを 1 つとみなす。閉じる前に切れていれば、文の終わりまで。
function endOf(text, at, stop) {
  const start = at;
  const scheme = /(?:Bearer|Basic)\s+/iy;
  scheme.lastIndex = at;
  if (scheme.test(text)) at = scheme.lastIndex;
  const quote = /(\\*["'])[^]*?(?:(?<!\\)\1|$)/y; // 文の中の JSON では、引用符の前に \ が付く。
  const whole = /["'\\{[]/.test(text[at] ?? ""); // 引用符か括弧で始まる値は、それが閉じたら終わり。
  let depth = 0;
  while (at < text.length) {
    quote.lastIndex = at;
    if ((at === start || /[\s([{:,=]/.test(text[at - 1])) && quote.test(text)) at = quote.lastIndex;
    else if (!depth && stop.test(text[at])) return at;
    else {
      if (/[([{]/.test(text[at])) depth++;
      else if (depth && /[)\]}]/.test(text[at])) depth--;
      at++;
    }
    if (whole && !depth) return at;
  }
  return at;
}

const placeOf = (url, line, column) => (url ? `${maskAddress(url)}${line === undefined ? "" : `:${line + 1}`}${column === undefined ? "" : `:${column + 1}`}` : null);

// Chrome が持っている分を、届け直させて集める。別のサイトの枠と、ほかの拡張が出したものは除く。
async function collect(tabId, turn, use) {
  const contexts = new Map();
  const [logs, notes] = [[], []];
  const listen = ({ tabId: from }, method, found) => {
    if (from !== tabId) return;
    if (method === "Runtime.executionContextCreated") contexts.set(found.context.id, found.context);
    else if (method === "Runtime.consoleAPICalled") logs.push({ ...found, context: found.executionContextId });
    else if (method === "Runtime.exceptionThrown") logs.push({ ...found, context: found.exceptionDetails.executionContextId });
    else if (method === "Log.entryAdded") notes.push(found.entry);
  };
  return connected(tabId, async (send) => {
    const ask = (method, given) => within(send(method, given), turn.due, "stuck");
    chrome.debugger.onEvent.addListener(listen);
    try {
      await ask("Runtime.enable");
      await ask("Log.enable");
      chrome.debugger.onEvent.removeListener(listen); // ここから後の分は、次に読む。
      const readable = new Set();
      for (const { id, origin, auxData } of contexts.values()) if (auxData?.isDefault && (await granted(origin, "read"))) readable.add(id);
      return await use({ logs, notes, readable, ask });
    } finally {
      chrome.debugger.onEvent.removeListener(listen);
      for (const method of ["Runtime.disable", "Log.disable"]) send(method).catch(() => {}); // 接続が残っても、次の enable でまた届くように。
    }
  });
}

// since より後を、古い順に limit 件まで選ぶ。floor は、前の会話が手放した時刻で、それより前の分は見せない。revision は、返した最後の時刻。同じ時刻の分は分けない。
async function pick(documentId, { logs, notes }, found, { since, contains, floor, limit = 100 }, write) {
  const [page, time] = since?.split("@") ?? [];
  const after = Math.max(Number(time) || 0, floor);
  const all = found.filter(({ timestamp }) => timestamp > after).sort((a, b) => a.timestamp - b.timestamp);
  const entries = [];
  let seen = after;
  let more = false;
  for (const each of all) {
    if (entries.length >= limit && each.timestamp !== seen) {
      more = true;
      break;
    }
    seen = each.timestamp;
    const { text, ...rest } = await write(each);
    const masked = maskLog(text);
    if (contains && !masked.toLowerCase().includes(contains.toLowerCase())) continue;
    entries.push({ time: new Date(each.timestamp).toISOString(), ...rest, text: masked });
  }
  const lost = [logs, notes].some((kept) => kept.length >= KEPT && Math.min(...kept.map(({ timestamp }) => timestamp)) > after);
  return { entries, revision: `${documentId}@${seen}`, more, dropped: since && page !== documentId ? "page" : lost ? "old" : null };
}

// --- コンソール ---

const plain = ({ type, value, description, subtype }) => (type === "string" ? value : subtype === "null" ? "null" : (description ?? String(value ?? type)));
const quoted = (item) => (item.type === "string" ? JSON.stringify(maskLog(item.value)) : plain(item));

function inner({ description, subtype, properties, overflow }) {
  const list = properties.map((each) => (subtype === "array" ? "" : `${each.name}: `) + (secretKey(each.name) ? "***" : quoted(each)));
  if (overflow) list.push("…");
  return subtype === "array" ? `[${list.join(", ")}]` : `${description === "Object" ? "" : `${description} `}{${list.join(", ")}}`;
}

// 2 段目の長い文は、Chrome が途中を「…」で省いて届ける。後ろは名前が欠けていて伏せられないことがあるので、捨てる。
const shorten = (item) => (item.type === "string" ? { ...item, value: item.value.replace(/…[^]*/, "…") } : item);

// 引数を 1 つ文にする。物は 2 段まで開く。中身は、出したときではなく今のもの。getter は動かさない。
async function show(item, ask) {
  if (item.type !== "object" || !item.objectId || (item.subtype && item.subtype !== "array")) return plain(item);
  const { result } = await ask("Runtime.getProperties", { objectId: item.objectId, ownProperties: true, generatePreview: true });
  const own = result.filter(({ enumerable, value }) => enumerable && value);
  const properties = own.slice(0, 50).map(({ name, value }) => {
    const nested = value.preview && (!value.subtype || value.subtype === "array");
    return { name, type: nested ? "object" : value.type, value: value.value, subtype: value.subtype, description: nested ? inner({ ...value.preview, properties: value.preview.properties.map(shorten) }) : value.description };
  });
  return inner({ description: item.className, subtype: item.subtype, properties, overflow: own.length > 50 });
}

// %s などの差し込みを、コンソールと同じように当てはめる。%c の飾りは捨てる。
async function wordsOf(args, ask) {
  const words = [];
  for (const item of args) words.push(await show(item, ask));
  if (args[0]?.type !== "string") return words.join(" ");
  const first = words.shift().replace(/%([sdifoOc%])/g, (all, kind) => (kind === "%" ? "%" : !words.length ? all : kind === "c" ? (words.shift(), "") : words.shift()));
  return [first, ...words].join(" ");
}

export const consoleOf = (tabId, documentId, given, turn) => collect(tabId, turn, (kept) => {
  const levelOf = (each) => (each.args ? (LEVELS[each.type] ?? "log") : each.level === "verbose" ? "debug" : each.level);
  const found = [...kept.logs.filter(({ args, context }) => args && kept.readable.has(context)), ...kept.notes.filter(({ level }) => level !== "error")];
  return pick(documentId, kept, found.filter((each) => !given.level || levelOf(each) === given.level), given, async (each) => {
    const frame = each.stackTrace?.callFrames[0];
    return {
      level: levelOf(each),
      text: each.args ? await wordsOf(each.args, kept.ask) : each.text,
      source: frame ? placeOf(frame.url, frame.lineNumber, frame.columnNumber) : placeOf(each.url, each.lineNumber),
    };
  });
});

// --- エラー ---

export const errorsOf = (tabId, documentId, given, turn) => collect(tabId, turn, (kept) => {
  const kindOf = (each) => (each.exceptionDetails ? "exception" : (KINDS[each.source] ?? "other"));
  const found = [...kept.logs.filter(({ exceptionDetails, context }) => exceptionDetails && kept.readable.has(context)), ...kept.notes.filter(({ level }) => level === "error")];
  return pick(documentId, kept, found.filter((each) => !given.kind || kindOf(each) === given.kind), given, async (each) => {
    const { text, exception, url, lineNumber, columnNumber } = each.exceptionDetails ?? each;
    return {
      kind: kindOf(each),
      text: exception ? `${text} ${await show(exception, kept.ask)}` : text,
      source: placeOf(url, lineNumber, columnNumber),
    };
  });
});
