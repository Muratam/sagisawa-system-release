/** 閉じた mermaid の囲み。描き終わるまでと、描けないときは、元のコードを出す */
import { createContext, useContext, useEffect, useRef, useState } from "react";
import { useModal } from "./modal.tsx";
import { CodeBlock, CopyButton } from "../shared/components/Code.tsx";
import { drawFigure, drawnFigure, type Figure } from "./figure.ts";
import s from "./mermaid.module.css";

const OpenFigure = createContext<(figure: Figure) => void>(() => {});

/** 全画面の図を 1 つ持つ。文が確定すると Mermaid は作り直されるので、その外に置いて、開いた図が閉じないようにする */
export function Figures({ children }: { children: React.ReactNode }) {
  const [figure, setFigure] = useState<Figure | null>(null);
  return (
    <OpenFigure.Provider value={setFigure}>
      {children}
      {figure ? <Zoom figure={figure} onClose={() => setFigure(null)} /> : null}
    </OpenFigure.Provider>
  );
}

export function Mermaid({ code }: { code: string }) {
  const [figure, setFigure] = useState(() => drawnFigure(code));
  const [asCode, setAsCode] = useState(false);
  const open = useContext(OpenFigure);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (figure || !box.current) return;
    let stop = false;
    drawFigure(code, box.current).then(
      (x) => {
        if (!stop) setFigure(x);
      },
      () => {}, // コードを出したままにする
    );
    return () => {
      stop = true;
    };
  }, [code, figure]);
  if (!figure)
    return (
      <div ref={box}>
        <CodeBlock code={code} lang="mermaid" />
      </div>
    );
  return (
    <div className={s.figure}>
      <div className={s.bar}>
        <div role="group" aria-label="表示">
          <button type="button" aria-pressed={!asCode} onClick={() => setAsCode(false)}>図</button>
          <button type="button" aria-pressed={asCode} onClick={() => setAsCode(true)}>コード</button>
        </div>
        <button type="button" onClick={() => open(figure)}>拡大</button>
        <CopyButton text={code} />
      </div>
      {asCode ? (
        <pre className={s.code}>{code}</pre>
      ) : (
        // キーボードと読み上げでは、上の「拡大」で開く
        <div className={s.view} onClick={() => open(figure)}>
          <img src={figure.url} width={figure.width} height={figure.height} style={{ width: `min(${figure.width}px, ${(120 * figure.width) / figure.height}vh)` }} alt="図" />
        </div>
      )}
    </div>
  );
}

type Point = { x: number; y: number };
/** zoom は全体が収まる大きさの何倍か、x・y は画面の中央から図の中央までの距離 */
type View = Point & { zoom: number };
const WHOLE: View = { zoom: 1, x: 0, y: 0 };
/** 小さい図を全画面で開いたときに、元の大きさの何倍まで広げるか */
const FIT_MAX = 2;
/** 全体を出すときに、図の周りに空ける幅（px） */
const EDGE = 12;
/** 元の大きさと、全体が収まる大きさの、どちらからも少なくともここまで拡大できる */
const ZOOM_MAX = 4;
const STEP = 1.4;

const between = (x: number, low: number, high: number) => Math.min(Math.max(x, low), high);
const middle = (ps: readonly Point[]): Point => ({ x: ps.reduce((n, p) => n + p.x, 0) / ps.length, y: ps.reduce((n, p) => n + p.y, 0) / ps.length });
const spread = (ps: readonly Point[]): number => (ps.length < 2 ? 0 : Math.hypot(ps[0].x - ps[1].x, ps[0].y - ps[1].y));

/** 全画面の図。ドラッグで動かし、ピンチ・ホイール・ボタンで拡大と縮小をする */
function Zoom({ figure, onClose }: { figure: Figure; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const stage = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState({ width: 0, height: 0 });
  const [view, setView] = useState(WHOLE);
  const fingers = useRef(new Map<number, Point>());
  const fit = Math.min((size.width - EDGE * 2) / figure.width, (size.height - EDGE * 2) / figure.height, FIT_MAX);

  /** at（画面の中央からの位置）にある所を動かさずに by 倍し、move だけずらす。図の端は画面の中に入り込ませない */
  const change = (by: number, at: Point = { x: 0, y: 0 }, move: Point = { x: 0, y: 0 }) =>
    setView((old) => {
      const zoom = between(old.zoom * by, 1, ZOOM_MAX / Math.min(fit, 1));
      const real = zoom / old.zoom;
      const roomX = Math.max(0, (figure.width * fit * zoom - size.width) / 2);
      const roomY = Math.max(0, (figure.height * fit * zoom - size.height) / 2);
      return { zoom, x: between(at.x - (at.x - old.x) * real + move.x, -roomX, roomX), y: between(at.y - (at.y - old.y) * real + move.y, -roomY, roomY) };
    });
  const place = (e: { clientX: number; clientY: number }): Point => {
    const r = stage.current!.getBoundingClientRect();
    return { x: e.clientX - r.left - r.width / 2, y: e.clientY - r.top - r.height / 2 };
  };

  useModal(dialog, onClose);
  const latest = useRef({ change, place });
  useEffect(() => {
    latest.current = { change, place };
  });
  useEffect(() => {
    const el = stage.current;
    if (!el) return;
    const ro = new ResizeObserver(() => {
      setSize({ width: el.clientWidth, height: el.clientHeight });
      setView(WHOLE);
    });
    ro.observe(el);
    // React の onWheel では、ページの拡大（Ctrl＋ホイールとトラックパッドのピンチ）を止められない
    const wheel = (e: WheelEvent) => {
      e.preventDefault();
      const px = e.deltaMode === WheelEvent.DOM_DELTA_LINE ? e.deltaY * 16 : e.deltaY;
      latest.current.change(Math.exp(-px * (e.ctrlKey ? 0.01 : 0.002)), latest.current.place(e));
    };
    el.addEventListener("wheel", wheel, { passive: false });
    return () => {
      ro.disconnect();
      el.removeEventListener("wheel", wheel);
    };
  }, []);

  const lift = (e: React.PointerEvent) => fingers.current.delete(e.pointerId);
  return (
    <dialog ref={dialog} className={s.dialog} aria-label="図の拡大">
      <div className={s.bar}>
        <button type="button" aria-label="縮小" disabled={view.zoom <= 1} onClick={() => change(1 / STEP)}>−</button>
        <button type="button" aria-label="拡大" onClick={() => change(STEP)}>＋</button>
        <button type="button" onClick={() => setView(WHOLE)}>全体</button>
        <button type="button" className={s.close} onClick={() => dialog.current?.close()}>閉じる</button>
      </div>
      <div
        ref={stage}
        className={s.stage}
        onPointerDown={(e) => {
          e.currentTarget.setPointerCapture(e.pointerId);
          fingers.current.set(e.pointerId, place(e));
        }}
        onPointerMove={(e) => {
          if (!fingers.current.has(e.pointerId)) return;
          const old = [...fingers.current.values()];
          fingers.current.set(e.pointerId, place(e));
          const now = [...fingers.current.values()];
          const from = middle(old);
          const to = middle(now);
          change(spread(old) ? spread(now) / spread(old) : 1, from, { x: to.x - from.x, y: to.y - from.y });
        }}
        onPointerUp={lift}
        onPointerCancel={lift}
      >
        {size.width ? (
          <img src={figure.url} alt="図" draggable={false} style={{ width: figure.width * fit * view.zoom, height: figure.height * fit * view.zoom, transform: `translate(-50%, -50%) translate(${view.x}px, ${view.y}px)` }} />
        ) : null}
      </div>
    </dialog>
  );
}
