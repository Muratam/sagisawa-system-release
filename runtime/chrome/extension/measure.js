// ページの中で、表示の速さを Performance API から読む部分（Content Script）。page.js の後に入れ、同じ場所で動く。
//
// Chrome が読み込みの最初から残している分を読むだけで、何も始めない。別サイトの枠の中のことは入らない。裏のタブで読み込んだページは描かれないので、描画に関わる値がない。
const TOP = 5;
const FULL = { resource: 250, "layout-shift": 150, longtask: 200 }; // Chrome が残す件数

// 残っている分を、待たずに受け取る。
function kept(type) {
  const observer = new PerformanceObserver(() => {});
  observer.observe({ type, buffered: true });
  const found = observer.takeRecords();
  observer.disconnect();
  return found;
}

const spent = (time) => (time > 0 ? Math.round(time) : null); // 0 は、まだか、測れない。
const ranked = (items, key) => items.filter((item) => item[key]).sort((a, b) => b[key] - a[key]).slice(0, TOP);

function shown(node) {
  const el = node instanceof Element ? node : node?.parentElement;
  return el?.isConnected ? describe(entryOf(el)) : null;
}

// 表示のずれ（CLS）。1 秒以内に続くずれを、5 秒までまとめて足し、一番大きいものを点数にする。
function scoreOf(shifts) {
  let [best, sum, start, last] = [0, 0, 0, -Infinity];
  for (const { startTime, value } of shifts) {
    if (startTime - last >= 1000 || startTime - start >= 5000) [sum, start] = [0, startTime];
    sum += value;
    last = startTime;
    best = Math.max(best, sum);
  }
  return best;
}
const fine = (value) => Math.round(value * 10000) / 10000;

function requestOf(entry) {
  const page = entry.entryType === "navigation";
  const hidden = !entry.responseStart && !entry.transferSize && !entry.decodedBodySize; // 別サイトが大きさを明かしていない。
  return {
    url: maskAddress(entry.name), kind: page ? "document" : entry.initiatorType, start: Math.round(entry.startTime), ms: Math.round(page ? entry.responseEnd : entry.duration),
    size: hidden ? null : entry.transferSize, cached: !entry.transferSize && entry.decodedBodySize > 0,
  };
}

operations.measure = () => {
  const [navigation] = performance.getEntriesByType("navigation");
  const paints = Object.fromEntries(performance.getEntriesByType("paint").map(({ name, startTime }) => [name, startTime]));
  const largest = kept("largest-contentful-paint").at(-1);
  const resources = performance.getEntriesByType("resource");
  const requests = [navigation, ...resources].filter(({ name }) => /^https?:/.test(name)).map(requestOf);
  const all = kept("layout-shift");
  const shifts = all.filter(({ hadRecentInput }) => !hadRecentInput);
  const tasks = kept("longtask");
  const own = tasks.filter(({ name }) => /^(self|same-origin)/.test(name)); // ほかは、別サイトの枠の処理
  const frames = kept("long-animation-frame");
  // その処理の間に一番長く動いた、このページの JavaScript
  const scriptOf = ({ startTime, duration }) => {
    const scripts = frames.flatMap((frame) => [...frame.scripts]).filter((each) => each.windowAttribution === "self" && each.sourceURL && each.startTime < startTime + duration && each.startTime + each.duration > startTime);
    const [script] = scripts.sort((a, b) => b.duration - a.duration);
    return script && { script: maskAddress(script.sourceURL), ...(script.sourceFunctionName && { function: cut(script.sourceFunctionName) }) };
  };
  return {
    ...heading(),
    visible: performance.getEntriesByType("visibility-state")[0]?.name === "visible",
    times: {
      first_byte: spent(navigation.responseStart), response_end: spent(navigation.responseEnd),
      first_paint: spent(paints["first-paint"]), first_contentful_paint: spent(paints["first-contentful-paint"]), largest_contentful_paint: spent(largest?.startTime),
      dom_content_loaded: spent(navigation.domContentLoadedEventEnd), load: spent(navigation.loadEventEnd),
    },
    largest: largest ? { size: largest.size, url: largest.url ? maskAddress(largest.url) : null, element: shown(largest.element) } : null,
    layout_shift: {
      score: fine(scoreOf(shifts)), count: shifts.length,
      top: ranked(shifts, "value").map(({ startTime, value, sources }) => ({ start: Math.round(startTime), score: fine(value), elements: sources.slice(0, 3).map(({ node }) => shown(node)).filter(Boolean) })),
    },
    long_tasks: {
      count: own.length, total_ms: Math.round(own.reduce((sum, { duration }) => sum + duration, 0)), blocking_ms: Math.round(own.reduce((sum, { duration }) => sum + Math.max(0, duration - 50), 0)),
      top: ranked(own, "duration").map((task) => ({ start: Math.round(task.startTime), ms: Math.round(task.duration), ...scriptOf(task) })),
    },
    requests: { count: requests.length, size: requests.reduce((sum, { size }) => sum + size, 0), unknown: requests.filter(({ size }) => size === null).length, largest: ranked(requests, "size"), slowest: ranked(requests, "ms") },
    cut: resources.length >= FULL.resource || all.length >= FULL["layout-shift"] || tasks.length >= FULL.longtask,
  };
};
