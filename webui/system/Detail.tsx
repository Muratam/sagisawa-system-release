/**
 * ツールの 1 回の実行で届いた入出力。ツールの種類によらず、届いた JSON を読みやすく並べ、そのままの形にも切り替えられる。
 * 行を開いて見えている間だけ読み、ここから外には残さない（秘密が混ざり得る）。読み方と会話は DetailSlot から受け取る
 */
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { toolName, type FoldItem } from "./fold.ts";
import { FoldRow } from "./Fold.tsx";
import { asError, type Hidden } from "../core/api.ts";
import { Output, useSeen } from "./Job.tsx";
import { STEP } from "./jobTail.ts";
import { bytesText, decodeOutput, detailHead, detailRows, readable, timeText, type Cut } from "../core/model.ts";
import type { System } from "./parts.tsx";
import s from "./system.module.css";

/** id は開いている会話 */
export type DetailSource = Pick<System, "readDetail" | "readBlob" | "readHidden"> & { id: string };
export const DetailSlot = createContext<DetailSource | null>(null);

const WAIT_MS = 1000;
const DOWN_MS = 5000;
/** 押さずに続けて読む量（バイト） */
const LIMIT = STEP * 4;
const fold = (key: string, name: string, desc: string | null = null): FoldItem => ({ key, icon: "file", name, tone: "plain", parts: [], bg: null, desc: desc ? { text: desc } : null, at: "" });

/** 番号の無いツールの行と、経過に並ばなかったツールの行の中身。コマンドの番号がある行は Job.tsx の JobBody だけを出す */
export function DetailBody({ message, step }: { message: number; step: number }) {
  const { ref, seen, ever } = useSeen();
  const src = useContext(DetailSlot);
  return (
    <div ref={ref} className={s.job}>
      {/* 会話が替わっても、同じ番号の行が使い回されることがある。前の会話の中身を残さない */}
      {ever && src ? <Opened key={src.id} src={src} message={message} step={step} active={seen} /> : null}
    </div>
  );
}

function Opened({ src: { id, readDetail, readBlob }, message, step, active }: { src: DetailSource; message: number; step: number; active: boolean }) {
  const [got, setGot] = useState({ text: "", lost: 0, state: "reading" as "reading" | "more" | "open" | "end" });
  const [error, setError] = useState("");
  const [limit, setLimit] = useState(LIMIT);
  const [raw, setRaw] = useState(false);
  const at = useRef({ offset: 0, text: "", decoder: new TextDecoder() });
  useEffect(() => {
    if (!active) return;
    let stop = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const tick = async () => {
      let wait = 0;
      try {
        const x = await readDetail(id, message, step, at.current.offset);
        if (stop) return;
        at.current.text += decodeOutput(at.current.decoder, x);
        at.current.offset = x.next_offset;
        setError("");
        const full = x.more && x.next_offset >= limit;
        if (!x.more || full) setGot({ text: at.current.text, lost: x.lost_count, state: full ? "more" : x.open ? "open" : "end" });
        if (full || (!x.more && !x.open)) return;
        if (!x.more) wait = WAIT_MS;
      } catch (e) {
        if (stop) return;
        const err = asError(e);
        if (err.status === 404) return setError("記録を読めない。");
        setError(`記録を読めない（${err.message}）。つなぎ直している。`);
        wait = DOWN_MS;
      }
      timer = setTimeout(tick, wait);
    };
    void tick();
    return () => {
      stop = true;
      clearTimeout(timer);
    };
  }, [active, id, limit, message, readDetail, step]);
  const rows = useMemo(() => detailRows(got.text), [got.text]);
  return (
    <>
      {rows.length ? (
        <div className={s.opsRow}>
          <button type="button" aria-pressed={raw} onClick={() => setRaw(!raw)}>
            {raw ? "読みやすく表示" : "生データを表示"}
          </button>
        </div>
      ) : null}
      {rows.map((x, i) => (
        <section key={i}>
          {x.lost ? <Lost n={x.lost} /> : null}
          <h4>{detailHead(x)}</h4>
          <pre className={s.output}>{raw || x.data === undefined ? x.raw : readable(x.data, x.cut)}</pre>
          {x.cut.map((c) => (
            <Long key={c.path.join("\n")} id={id} cut={c} read={readBlob} active={active} />
          ))}
        </section>
      ))}
      {got.lost ? <Lost n={got.lost} /> : null}
      {error ? (
        <p className={s.bad} role="alert">
          {error}
        </p>
      ) : got.state === "reading" ? (
        <p className={s.note}>読み込み中…</p>
      ) : got.state === "open" ? (
        <p className={s.note}>続きを待っている…</p>
      ) : !rows.length && !got.lost ? (
        <p className={s.note}>記録が無い</p>
      ) : null}
      {got.state === "more" ? (
        <div className={s.opsRow}>
          <button
            type="button"
            onClick={() => {
              setGot((x) => ({ ...x, state: "reading" }));
              setLimit(at.current.offset + LIMIT);
            }}
          >
            続きを読む
          </button>
        </div>
      ) : null}
    </>
  );
}

const Lost = ({ n }: { n: number }) => <p className={s.bad}>ここで {n} 件を保存できなかった</p>;

/** 長いので別に残した文字列。押すと、コマンドの出力と同じように分けて読む */
function Long({ id, cut, read, active }: { id: string; cut: Cut; read: DetailSource["readBlob"]; active: boolean }) {
  // open は読み始める位置と、開くたびに変わる番号
  const [open, setOpen] = useState<{ from: number; turn: number } | null>(null);
  const part = useCallback(async (_: number, offset: number) => ({ job_id: 0, returncode: 0, ...(await read(id, cut.blob, offset)) }), [id, cut.blob, read]);
  const move = (from: number) => setOpen((x) => ({ from, turn: (x?.turn ?? 0) + 1 }));
  return (
    <>
      <h4>
        <bdi>{cut.path.join(".")}</bdi>（{bytesText(cut.size)}）
      </h4>
      {open ? (
        <Output key={open.turn} read={part} number={0} active={active} from={open.from} size={cut.size} fresh={null} onOpen={move} />
      ) : (
        <div className={s.opsRow}>
          <button type="button" onClick={() => move(0)}>
            読む
          </button>
        </div>
      )}
    </>
  );
}

/** 経過に並べなかったツール。開いたら、少しずつ一覧を読む */
export function HiddenTools(props: { message: number; count: number }) {
  const src = useContext(DetailSlot);
  return src ? <HiddenList key={src.id} src={src} {...props} /> : null;
}

function HiddenList({ src, message, count }: { src: DetailSource; message: number; count: number }) {
  const [rows, setRows] = useState<Hidden["items"]>([]);
  const [state, setState] = useState<"" | "reading" | "more" | "end" | "bad">("");
  const more = async () => {
    if (state === "reading") return;
    setState("reading");
    try {
      // 0 なら、経過に並ばなかった最初の分から
      const x = await src.readHidden(src.id, message, rows.at(-1)?.id ?? 0);
      setRows((old) => [...old, ...x.items]);
      setState(x.more ? "more" : "end");
    } catch {
      setState("bad");
    }
  };
  return (
    <FoldRow
      it={fold("hidden", `ほか ${count} 件のツール`)}
      onOpen={(open) => {
        if (open && state === "") void more();
      }}
      extra={
        <div className={s.job}>
          {rows.map((x) => (
            <HiddenRow key={x.id} x={x} message={message} />
          ))}
          {state === "bad" ? (
            <p className={s.bad} role="alert">
              一覧を読めなかった
            </p>
          ) : null}
          {state === "bad" || rows.length < count ? (
            <div className={s.opsRow}>
              <button type="button" disabled={state === "reading"} onClick={() => void more()}>
                {state === "reading" ? "読み込み中…" : state === "bad" ? "もう一度読む" : "続きを読む"}
              </button>
            </div>
          ) : null}
        </div>
      }
    />
  );
}

function HiddenRow({ x, message }: { x: Hidden["items"][number]; message: number }) {
  const it = useMemo(() => fold(String(x.id), toolName(x.tool), timeText(x.at)), [x]);
  return <FoldRow it={it} extra={<DetailBody message={message} step={x.id} />} />;
}
