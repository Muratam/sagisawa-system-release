/**
 * 作業中の欄の一番上の、このホストの使用量。別のホストの分は出さず、読まない。取得と計算は usage.ts。
 * 1 行目はこのホストの CPU・メモリ・ディスク、その下は利用枠を 1 枠 1 行で、アイコン・帯・割合・残り時間の列をそろえる。取得できず前の値を出しているときだけ、一番下に小さくその時刻
 */
import { useState } from "react";
import { hhmm, sizeText } from "../core/format.ts";
import claudeGpt from "./claude-antigravity.webp";
import { providerName, resetAt } from "../core/model.ts";
import { Face } from "./parts.tsx";
import { PROVIDERS, isStale, leftText, linesOf, useHostMetrics, useQuotas, useSecond, useVisible, type AgyGroup, type HostUsage, type Meter, type Quotas } from "./usage.ts";
import s from "./system.module.css";
import u from "./usage.module.css";

const pct = (v: number) => `${Math.round(v)}%`;
const share = (used: number, total: number) => (total > 0 ? Math.max(0, Math.min(100, (used * 100) / total)) : null);
const AGY_NAME: Readonly<Record<AgyGroup, string>> = { gemini: "Antigravity (Gemini)", "claude-gpt": "Antigravity (Claude / GPT)" };

/** on は欄が見えているか、instance はランタイムの識別子（読めていなければ ""）、down はランタイムを読めていないか */
export function Usage({ on, instance, down }: { on: boolean; instance: string; down: boolean }) {
  const live = useVisible() && on;
  const { metrics, failed: missed } = useHostMetrics(live, instance);
  // 識別子を一度も読めていなければ、計測は頼めない
  const failed = missed || (!instance && down);
  const { quotas, failed: lost } = useQuotas(live, instance);
  const now = useSecond(live);
  const notes = [
    failed && metrics ? `このホストは ${hhmm(new Date(metrics.at).toISOString())} の値` : "",
    ...quotas.map((q) => (q.failed && q.fetched_at ? `${providerName(q.provider)} は ${hhmm(q.fetched_at)} の値` : "")),
  ].filter(Boolean);
  return (
    <section className={`${s.sect} ${u.usage}`} aria-label="使用量">
      <Host m={metrics} failed={failed} />
      {PROVIDERS.map((p) => (
        <Provider key={p} provider={p} q={quotas.find((q) => q.provider === p)} lost={lost} now={now} />
      ))}
      {notes.length ? <p className={u.foot}>{notes.join("・")}</p> : null}
    </section>
  );
}

/** 帯と割合の色の段（70% から注意、85% から異常）と、読み上げの言葉 */
const levelOf = (v: number) => (v >= 85 ? { tone: "bad", word: "多い" } : v >= 70 ? { tone: "warn", word: "やや多い" } : { tone: undefined, word: "正常" });

function Host({ m, failed }: { m: HostUsage | null; failed: boolean }) {
  const of = (x: { used: number; total: number }) => `${sizeText(x.used)} / ${sizeText(x.total)}`;
  const items: readonly { name: string; v: number | null; note: string }[] = [
    { name: "CPU", v: m?.cpu ?? null, note: m ? `${m.cores} コア` : "" },
    { name: "メモリ", v: m && share(m.memory.used, m.memory.total), note: m ? of(m.memory) : "" },
    // 一般の OS ユーザーが使える分に対する割合（df と同じ）
    { name: "ディスク", v: m && share(m.storage.used, m.storage.used + m.storage.free), note: m ? `${of(m.storage)}（残り ${sizeText(m.storage.free)}）` : "" },
  ];
  return (
    <div className={u.host} role="group" aria-label="このホスト">
      {items.map(({ name, v, note }) => {
        const level = v === null ? null : levelOf(v);
        const label = v === null ? `このホストの${name}の使用率は不明` : `このホストの${name} ${pct(v)}（${level?.word}）`;
        return (
          <span key={name} className={u.hostItem} data-tone={level?.tone} role="img" aria-label={label} title={[label, note].filter(Boolean).join("\n")}>
            <span className={u.hostName}>{name}</span>
            <span className={u.hostPct}>{v === null ? "—" : pct(v)}</span>
            <span className={`${u.gauge} ${u.bar} ${u.hostBar}`}>{v === null ? null : <span className={u.fill} style={{ width: `${v}%` }} />}</span>
          </span>
        );
      })}
      {failed ? <span className={u.hostOld}>{m ? "古い" : "取れない"}</span> : null}
    </div>
  );
}

/** q が無いのは、まだ読めていないとき。lost は控えを読めなかったか */
function Provider({ provider, q, lost, now }: { provider: string; q: Quotas | undefined; lost: boolean; now: number }) {
  const name = providerName(provider);
  const face = <Face provider={provider} className={s.face} />;
  const lines = q ? linesOf(q, now) : [];
  const missed = lost || !!q?.failed;
  if (!lines.length)
    return (
      <div className={u.row} role="group" aria-label={name}>
        <span className={u.who} title={name}>
          {face}
        </span>
        <span className={u.none}>{!missed && (!q || q.checking) ? "読んでいる" : "取れない"}</span>
      </div>
    );
  const note = missed ? "取れない" : q && isStale(q, now) ? "古い" : "";
  return lines.map((x, i) => {
    if (x.kind === "pair") {
      const mark = x.group === "gemini" ? face : <img src={claudeGpt} alt="" width={18} height={18} decoding="async" />;
      return <Pair key={x.group} name={AGY_NAME[x.group]} mark={mark} short={x.short} week={x.week} note={note} />;
    }
    const { label, used, ideal, passed } = x.meter;
    const who = `${name}の${label}の上限`;
    return (
      <div key={i} className={u.row} role="group" aria-label={who}>
        <span className={u.who} title={who}>
          {face}
          {label === "週" ? null : <span className={u.label}>{label}</span>}
        </span>
        <span className={`${u.gauge} ${u.bar}`} data-passed={passed || undefined} role="img" aria-label={`${who}の ${pct(used)} を使用${ideal === null ? "" : `。今の目安は ${pct(ideal)}`}`}>
          <Fill x={x.meter} />
        </span>
        <span className={u.pct}>{pct(used)}</span>
        <Left x={x.meter} note={note} />
      </div>
    );
  });
}

const Fill = ({ x }: { x: Meter }) => (
  <>
    {x.used > 0 ? <span className={u.fill} style={{ width: `${x.used}%` }} /> : null}
    {x.ideal === null ? null : <span className={u.ideal} style={{ left: `${x.ideal}%` }} title={`今の目安 ${pct(x.ideal)}`} />}
  </>
);

function Left({ x, note }: { x: Meter; note: string }) {
  const reset = resetAt(x.resetsAt);
  return (
    <span className={u.left} title={reset ? `${reset} にリセット` : undefined}>
      {x.passed ? (
        "リセット済み"
      ) : (
        <>
          <span className={u.leftWord}>残り </span>
          {leftText(x.left)}
        </>
      )}
      {note ? (
        <>
          <wbr />・{note}
        </>
      ) : null}
    </span>
  );
}

function detailOf(x: Meter | null): string {
  if (!x) return "未取得";
  const value = x.used > 0 && x.used < 0.01 ? "0.01%未満" : `${Number(x.used.toFixed(2))}%`;
  return x.passed ? `${value}（リセット済み）` : value;
}

/** Antigravity の 1 組。上の細い帯が 5 時間、下の帯が週で、割合と残り時間は週。アイコンか帯をなぞるか押すと、両方の割合を出す */
function Pair({ name, mark, short, week, note }: { name: string; mark: React.ReactNode; short: Meter | null; week: Meter | null; note: string }) {
  const [open, setOpen] = useState(false);
  const detail = `上 5時間 ${detailOf(short)}・下 週 ${detailOf(week)}`;
  return (
    <div className={u.row} role="group" aria-label={name}>
      <button
        type="button"
        className={u.pair}
        aria-label={`${name}の使用率、${detail}`}
        aria-expanded={open}
        onPointerEnter={(e) => {
          if (e.pointerType === "mouse") setOpen(true);
        }}
        onPointerLeave={(e) => {
          if (e.pointerType === "mouse") setOpen(false);
        }}
        onFocus={(e) => {
          if (e.currentTarget.matches(":focus-visible")) setOpen(true);
        }}
        onBlur={() => setOpen(false)}
        onClick={(e) => {
          e.currentTarget.focus({ preventScroll: true });
          setOpen(!open);
        }}
        onKeyDown={(e) => {
          if (e.key !== "Escape" || !open) return;
          e.stopPropagation();
          setOpen(false);
        }}
      >
        <span className={u.who}>{mark}</span>
        <span className={u.bars} aria-hidden>
          {[short, week].map((x, i) =>
            x ? (
              <span key={i} className={u.gauge} data-passed={x.passed || undefined}>
                <Fill x={x} />
              </span>
            ) : (
              <span key={i} />
            ),
          )}
        </span>
        {open ? (
          <span className={u.detail} aria-hidden>
            {detail}
          </span>
        ) : null}
      </button>
      <span className={u.pct}>{week ? pct(week.used) : "—"}</span>
      {week ? <Left x={week} note={note} /> : <span className={u.left}>{note || "週は未取得"}</span>}
    </div>
  );
}
