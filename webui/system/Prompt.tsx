/** 鷺沢システムが AI に渡していて、発言としては出ない文の行。会話の先頭の「起動時の指示文」（Prompt）と、発言ごとの「添えた文」（Added）。全文は長いので、開いたときに読む */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { FoldItem } from "./fold.ts";
import { FoldRow } from "./Fold.tsx";
import { Markdown } from "./Markdown.tsx";
import md from "../shared/components/Markdown.module.css";
import type { Message, Tool } from "../core/api.ts";
import type { System } from "./parts.tsx";
import { parseBody, parsePrompt, viewTool, type Part, type Project } from "./prompt.ts";
import ps from "./prompt.module.css";
import s from "./system.module.css";

const item = (key: string, name: string): FoldItem => ({ key, icon: "file", name, tone: "plain", parts: [], bg: null, desc: null, at: "" });
const PROMPT = item("prompt", "起動時の指示文");
const ADDED = item("added", "添えた文");
const loading = <p className={s.note}>読み込み中…</p>;
const missing = <p className={s.note}>記録なし</p>;
const unsent = <p className={s.note}>まだ渡していない</p>;

/** stay は開く前に行の位置を留め、hold は閉じた後に一番下を追うかを決め直す（useBottom） */
type Keep = { stay: (el: HTMLElement) => void; hold: () => void };

/** 開いたときに読む行。開き直すか read が変わると、もう一度読む。message は、位置を覚える行の名前 */
function Lazy<T>({ it, read, message, stay, hold, children }: { it: FoldItem; read: () => Promise<T>; message?: string; children: (x: T) => React.ReactNode } & Keep) {
  const [open, setOpen] = useState(false);
  const [got, setGot] = useState<{ x: T }>();
  const [bad, setBad] = useState(false);
  const row = useRef<HTMLDivElement>(null);
  const onOpen = useCallback(
    (now: boolean) => {
      setOpen(now);
      if (!now) hold();
    },
    [hold],
  );
  useEffect(() => {
    if (!open) return;
    let stop = false;
    read().then(
      (x) => {
        if (stop) return;
        setGot({ x });
        setBad(false);
      },
      () => {
        if (!stop) setBad(true);
      },
    );
    return () => {
      stop = true;
    };
  }, [open, read]);
  return (
    <div
      ref={row}
      data-message={message}
      aria-live="off"
      // 開いた中身は開閉の知らせより先に描かれ得るので、押した時点で留める
      onClickCapture={(e) => {
        if (!open && row.current && e.target instanceof Element && e.target.closest("summary")) stay(row.current);
      }}
    >
      <FoldRow
        it={it}
        onOpen={onOpen}
        extra={
          <div className={s.job}>
            {bad ? (
              <p className={s.bad} role="alert">
                読めなかった。行を開き直すと、もう一度読む。
              </p>
            ) : got ? (
              children(got.x)
            ) : (
              loading
            )}
          </div>
        }
      />
    </div>
  );
}

/** 名前・説明と、残りの項目（引数など）を渡したままの形で */
const toolText = ({ name, description, ...rest }: Tool): string => `${name}\n${description}\n${JSON.stringify(rest)}`;

/** 折りたたみ。React の onToggle は外側の行にも伝わるので使わない。位置は Sheet が保つ */
function Fold({ head, open = false, className = "", children }: { head: React.ReactNode; open?: boolean; className?: string; children: React.ReactNode }) {
  return (
    <details className={`${ps.fold} ${className}`} open={open}>
      <summary>{head}</summary>
      <div className={ps.inner}>{children}</div>
    </details>
  );
}

function Doc({ text }: { text: string }) {
  const bodies = useMemo(() => parseBody(text), [text]);
  return bodies.map((b, i) =>
    b.k === "raw" ? (
      <pre key={i} className={ps.raw}>{b.text}</pre>
    ) : (
      <div key={i} className={`${md.body} ${ps.doc}`}>
        <Markdown blocks={b.blocks} />
      </div>
    ),
  );
}

const LABEL: Record<string, string> = { path: "場所", guide: "案内" };

function Projects({ rows }: { rows: readonly Project[] }) {
  return (
    <table className={ps.table}>
      <thead>
        <tr>
          <th>名前</th>
          <th>説明と場所</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((r, i) => (
          <tr key={i}>
            <th scope="row">{r.name}</th>
            <td>
              {r.items.map(([key, value]) =>
                key === "description" ? (
                  <div key={key}>{value}</div>
                ) : (
                  <div key={key} className={ps.item}>
                    <span>{Object.hasOwn(LABEL, key) ? LABEL[key] : key}</span>
                    <code>{value}</code>
                  </div>
                ),
              )}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function PartView({ part, first }: { part: Part; first: boolean }) {
  switch (part.k) {
    case "text":
      return <Doc text={part.raw} />;
    case "unread":
      return <pre className={ps.raw}>{part.raw.trimEnd()}</pre>;
    case "section":
      return (
        <Fold head={part.title} open={first} className={part.level === 1 ? ps.top : ""}>
          <Doc text={part.body} />
        </Fold>
      );
    case "projects":
      return (
        <Fold head={<>登録プロジェクト<span className={ps.count}>{part.rows.length} 件</span></>}>
          <p className={ps.lead}>{part.lead}</p>
          <Projects rows={part.rows} />
        </Fold>
      );
    case "duty":
      return (
        <dl className={ps.duty}>
          {part.rows.map((r, i) => (
            <div key={i}>
              <dt>{r.name}</dt>
              <dd>{r.value}</dd>
            </div>
          ))}
        </dl>
      );
  }
}

function ToolRow({ tool }: { tool: Tool }) {
  const v = useMemo(() => viewTool(tool), [tool]);
  return (
    <Fold
      head={
        <span className={ps.tool}>
          <code>{v.name || "名前なし"}</code>
          <span>{v.description}</span>
        </span>
      }
    >
      {!v.args ? null : v.args.length ? (
        <table className={`${ps.table} ${ps.args}`}>
          <thead>
            <tr>
              <th>引数</th>
              <th>型</th>
              <th>必須</th>
            </tr>
          </thead>
          <tbody>
            {v.args.map((a) => (
              <tr key={a.name}>
                <th scope="row">{a.name}</th>
                <td>
                  <code>{a.type || "不明"}</code>
                  {a.description ? <div className={ps.about}>{a.description}</div> : null}
                  {a.rest ? <code className={ps.rest}>{a.rest}</code> : null}
                </td>
                <td>{a.need === null ? "不明" : a.need ? "必須" : "任意"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <p className={ps.lead}>引数なし</p>
      )}
      <Fold head="元の定義" open={v.more} className={ps.json}>
        <pre className={ps.raw}>{JSON.stringify(tool, null, 2)}</pre>
      </Fold>
    </Fold>
  );
}

/** 渡した文を 1 文字も変えずに写す */
function Copy({ text }: { text: string }) {
  const [said, setSaid] = useState("");
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  useEffect(() => () => clearTimeout(timer.current), []);
  const copy = async () => {
    let now = "コピーした";
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      now = "コピーできなかった";
    }
    setSaid(now);
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setSaid(""), 1500);
  };
  return (
    <button type="button" onClick={copy}>
      <span aria-live="polite">{said || "原文をコピー"}</span>
    </button>
  );
}

/** text があれば、整形した表示と原文を切り替えられる。children は、整形するかを受け取って描く */
function Sheet({ text, stay, hold, children }: { text: string | null; children: (raw: boolean) => React.ReactNode } & Keep) {
  const [raw, setRaw] = useState(false);
  return (
    <div
      // 開閉と切り替えでは、押したものの位置を留める
      onClickCapture={(e) => {
        const el = e.target instanceof Element ? e.target.closest<HTMLElement>("summary, [data-view]") : null;
        if (!el) return;
        const fold = el.matches("summary") ? el.parentElement : null;
        stay(fold ?? el);
        // 縮むときは、位置を直し終えてから、一番下を追うかを決め直す
        if (!(fold instanceof HTMLDetailsElement) || fold.open) requestAnimationFrame(() => requestAnimationFrame(hold));
      }}
    >
      {text === null ? null : (
        <div className={ps.bar}>
          <div role="group" aria-label="表示">
            <button type="button" data-view aria-pressed={!raw} onClick={() => setRaw(false)}>整形</button>
            <button type="button" data-view aria-pressed={raw} onClick={() => setRaw(true)}>原文</button>
          </div>
          <Copy text={text} />
        </div>
      )}
      {children(raw)}
    </div>
  );
}

function Text({ text }: { text: string }) {
  const parts = useMemo(() => parsePrompt(text), [text]);
  const first = parts.findIndex((p) => p.k === "section");
  return parts.map((p, i) => <PartView key={i} part={p} first={i === first} />);
}

/** 再起動で渡し直されることがあるので、開くたびに読み直す */
export function Prompt({ id, messages, read, ...keep }: { id: string; messages: readonly Message[]; read: System["readPrompt"] } & Keep) {
  const sent = messages.filter((m) => m.started_at);
  const given = sent.length > 0;
  const done = sent.filter((m) => m.status !== "pending").length;
  // ツールの定義は発言を渡した後に渡ることがある。開いたまま発言が渡るか返答が終わったら、読み直す
  const turn = `${sent.length}/${done}`;
  const load = useCallback(async () => ({ ...(await read(id)), turn }), [id, turn, read]);
  return (
    <Lazy it={PROMPT} read={load} message="prompt" {...keep}>
      {(x) =>
        x.text === null && x.turn !== turn ? (
          loading
        ) : x.text === null && !given ? (
          unsent
        ) : (
          <Sheet text={x.text} {...keep}>
            {(raw) => (
              <>
                {x.text === null ? missing : raw ? <pre className={s.output}>{x.text}</pre> : <Text text={x.text} />}
                <h4>ツールの定義{x.tools?.length ? <span className={ps.count}>{x.tools.length} 件</span> : null}</h4>
                {!x.tools ? (done && x.turn === turn ? missing : loading) : x.tools.length ? x.tools.map((t, i) => (raw ? <pre key={i} className={s.output}>{toolText(t)}</pre> : <ToolRow key={i} tool={t} />)) : <p className={s.note}>なし</p>}
                <h4>ユーザーの発言の前に毎回付ける文</h4>
                {x.mark ? <pre className={s.output}>{x.mark}</pre> : !sent.some((m) => m.source === "user") ? unsent : x.turn === turn ? missing : loading}
              </>
            )}
          </Sheet>
        )
      }
    </Lazy>
  );
}

/** 発言に添えて渡した文。渡した後は変わらない */
export function Added({ id, message, read, ...keep }: { id: string; message: number; read: System["readAdded"] } & Keep) {
  const load = useCallback(() => read(id, message), [id, message, read]);
  return (
    <Lazy it={ADDED} read={load} {...keep}>
      {(x) => x.map((text, i) => <pre key={i} className={s.output}>{text}</pre>)}
    </Lazy>
  );
}
