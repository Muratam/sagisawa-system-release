/** Chrome の「権限」の、サイトごとの許可の一覧。段階ごとに分け、検索・まとめてコピー・一括編集（Editor）を付ける。1 行の中身は PcSettings.tsx が渡す */
import { useEffect, useRef, useState } from "react";
import type { PcLevel, PcPermit, PcPermits, chromePermits } from "../core/api.ts";
import { Button } from "../shared/components/Button.tsx";
import { copyText } from "../shared/components/Code.tsx";
import { Icon } from "../shared/icons/Icon.tsx";
import { useHeld } from "../shared/useHeld.ts";
import { canAct, isCut, whyNot, type Host } from "./parts.tsx";
import { Failed } from "./Pc.tsx";
import { Frame } from "./PcDialog.tsx";
import { FEATURES, GRADES, SITE_WORDS as W } from "./pcTexts.ts";
import { bySite, levelsOf, namesOf, parseSites, planOf, textOf, type Plan, type Step } from "./siteLists.ts";
import type { Loaded } from "./usePcData.ts";
import p from "./pc.module.css";

/** 一括編集の適用中に pc.state.acting に入る名前。失敗もこの名前で残る */
export const BULK = "sites";
const LEVELS: readonly PcLevel[] = ["deny", "read", "operate"];

/** 読んだアイコン。asked は、そのときに調べたもの（found にないのは、見つからなかったもの） */
export type Icons = { asked: ReadonlySet<string>; found: ReadonlyMap<string, string> };

/**
 * サイトのアイコン。見つからないサイトは切れた鎖にして、名前の間違いに気づけるようにする。
 * 分からないだけのもの（読めなかった・known が偽でまだ調べていない・開いたタブがないと探せないポート付き・1 つも見つからず、読めたのか怪しいとき）は、地球のまま
 */
export function SiteIcon({ site, icons, known = true }: { site: string; icons: Pick<Loaded<Icons>, "data" | "error">; known?: boolean }) {
  const { asked, found } = icons.data ?? {};
  const src = found?.get(site);
  if (src) return <img src={src} alt="" className={p.itemIcon} />;
  if (known && !asked?.has(site) && !icons.error) return <span className={`${p.itemIcon} ${p.iconWait}`} />;
  if (known && asked?.has(site) && found?.size && !/:\d+$/.test(site))
    return (
      <span className={p.itemIcon} role="img" aria-label={W.noIcon} title={W.noIcon}>
        <Icon name="broken" className={p.itemIcon} />
      </span>
    );
  return <Icon name={FEATURES.chrome.icon} className={p.itemIcon} />;
}

type Api = ReturnType<typeof chromePermits>;
type Of = { host: Host; api: Api; x: Loaded<PcPermits>; data: PcPermits; icons: Loaded<Icons>; /** 未設定のサイトの今の扱い */ rest: React.ReactNode };

export function SiteLists({ row, none, ...of }: Of & { row: (item: PcPermit) => React.ReactNode; none: string }) {
  const [closed, setClosed] = useState<readonly PcLevel[]>([]);
  const [editing, setEditing] = useState<PcLevel | null>(null);
  const [query, setQuery] = useState("");
  const word = query.trim().toLowerCase();
  const items = [...of.data.items].sort(bySite);
  const hit = (x: PcPermit) => !!x.site?.toLowerCase().includes(word);
  return (
    <>
      <input type="search" className={p.search} placeholder={W.search} aria-label={W.search} value={query} onChange={(e) => setQuery(e.target.value)} />
      {LEVELS.map((level) => {
        const all = items.filter((x) => x.level === level);
        const shown = word ? all.filter(hit) : all;
        const { name, icon, color } = GRADES[level];
        const on = !closed.includes(level);
        return (
          <section key={level} aria-label={name}>
            <header className={p.category}>
              <h4>
                <button type="button" aria-expanded={on} onClick={() => setClosed(on ? [...closed, level] : closed.filter((x) => x !== level))}>
                  <Icon name="chevron" className={p.turn} />
                  <span style={{ color }} className={p.categoryIcon}>
                    <Icon name={icon} />
                  </span>
                  {name}
                  <span className={p.sub}>{W.count(all.length)}</span>
                  {word ? (
                    <span className={p.hits} data-some={shown.length > 0}>
                      {W.hits(shown.length)}
                    </span>
                  ) : null}
                </button>
              </h4>
              <Button kind="quiet" icon="listEdit" className={p.iconAct} title={W.edit(name)} aria-label={W.edit(name)} onClick={() => setEditing(level)} />
              <Copy names={all.map((x) => x.site ?? "")} label={W.copy(name)} />
            </header>
            {on && shown.length ? <ul className={p.list}>{shown.map(row)}</ul> : null}
            {on && !shown.length ? <p className={p.note}>{all.length ? W.noHit : none}</p> : null}
          </section>
        );
      })}
      {editing ? <Editor {...of} level={editing} onClose={() => setEditing(null)} /> : null}
    </>
  );
}

/** その段階の全部のコピー。済んだことはアイコンと読み上げで、失敗は文で知らせる */
function Copy({ names, label }: { names: readonly string[]; label: string }) {
  const [said, setSaid] = useState<{ ok: boolean; text: string } | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  useEffect(() => () => clearTimeout(timer.current), []);
  const copy = async (button: HTMLButtonElement) => {
    const ok = await copyText(textOf(names));
    button.focus({ preventScroll: true }); // 選んでコピーすると、フォーカスが外れる
    setSaid({ ok, text: ok ? W.copied(names.length) : W.notCopied });
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setSaid(null), ok ? 2000 : 10_000);
  };
  return (
    <>
      <Button kind="quiet" icon={said ? (said.ok ? "check" : "warn") : "copy"} data-said={said ? (said.ok ? "ok" : "bad") : undefined} className={p.iconAct} title={label} aria-label={label} disabled={!names.length} onClick={(e) => void copy(e.currentTarget)} />
      <span role="status" className={said && !said.ok ? p.notCopied : "sr-only"}>
        {said?.text}
      </span>
    </>
  );
}

/** 一覧を文字で編集し、違いを確かめてから 1 件ずつ適用する。違いはいつも今の許可から作るので、ほかでの変更を戻さず、止まった後も残りだけになる */
function Editor({ host, api, x, data, icons, rest, level, onClose }: Of & { level: PcLevel; onClose: () => void }) {
  const { pc, sys } = host;
  const { items } = data;
  const { clear } = pc;
  const [base, setBase] = useState(() => namesOf(items, level));
  const [text, setText] = useState(() => textOf(base));
  const [review, setReview] = useState(false);
  /** 最後に適用を始めた変更と、最後に送ったサイト。count はその前に済んだ数 */
  const [sent, setSent] = useState<{ steps: readonly Step[]; site: string; count: number } | null>(null);
  const [checking, setChecking] = useState(false);
  const [changed, setChanged] = useState(false);
  const stopped = useRef(false);
  const top = useRef<HTMLDivElement>(null);
  const field = useRef<HTMLTextAreaElement>(null);
  const running = pc.state.acting.includes(BULK);
  const { names, bad } = parseSites(text);
  const plan = planOf(base, names, items, level);
  const held = useHeld(JSON.stringify([review, running, plan.steps]));
  const now = levelsOf(items);
  const done = sent?.steps.filter(({ site, to }) => (now.get(site) ?? null) === to).length ?? 0;
  const { name } = GRADES[level];
  const failed = pc.state.failed[BULK];

  // 閉じたら、次の 1 件からは送らない
  useEffect(
    () => () => {
      stopped.current = true;
      clear(BULK);
    },
    [clear],
  );
  useEffect(() => {
    if (review) top.current?.focus();
  }, [review]);

  const back = () => {
    // ほかで変わった分も入れて、今の許可からの編集にする
    setText(textOf([...names.filter((site) => !plan.left.includes(site)), ...plan.joined]));
    setBase(namesOf(items, level));
    setReview(false);
    setSent(null);
    setChanged(false);
    clear(BULK);
    requestAnimationFrame(() => field.current?.focus());
  };
  const apply = async () => {
    stopped.current = false;
    setChecking(true);
    const fresh = await x.reload();
    setChecking(false);
    if (!fresh || stopped.current) return; // 読む間に閉じた
    const { steps } = planOf(base, names, fresh.items, level);
    const differs = JSON.stringify(steps) !== JSON.stringify(plan.steps);
    setChanged(differs);
    if (differs) return; // 見せたものと違うので、もう一度確かめてもらう
    let last = fresh;
    const ok = await x.write(pc, BULK, W.what, async (at, put) => {
      let count = 0;
      try {
        for (const { site, from, to } of steps) {
          if (stopped.current) break;
          if ((levelsOf(last.items).get(site) ?? null) !== from) continue; // 適用の間に、ほかで変わった
          setSent({ steps, site, count });
          last = await api.setItem(at, site, to);
          count++;
        }
      } finally {
        put(last); // 1 件ごとに渡すと、下の一覧も毎回描き直して遅くなる
      }
      return last;
    });
    if (ok && !planOf(base, names, last.items, level).steps.length) onClose();
  };

  if (!review)
    return (
      <Frame
        title={W.edit(name)}
        tag={host.name}
        keep
        onClose={onClose}
        foot={
          <>
            <Totals plan={plan} total={namesOf(items, level).length} />
            <Button onClick={onClose}>{W.cancel}</Button>
            <Button kind="primary" disabled={!!bad.length || !plan.steps.length} onClick={() => setReview(true)}>
              {W.review}
            </Button>
          </>
        }
      >
        <Outside plan={plan} />
        <textarea
          ref={field}
          className={p.sites}
          aria-label={W.field(name)}
          aria-invalid={!!bad.length}
          placeholder={W.example}
          value={text}
          onChange={(e) => setText(e.target.value)}
          rows={14}
          wrap="off"
          spellCheck={false}
          autoCapitalize="off"
          autoCorrect="off"
          autoComplete="off"
        />
        {bad.length ? (
          <div className={p.badLines} role="status">
            <p>{W.bad(bad.length)}</p>
            <ul>
              {bad.map((y) => (
                <li key={y.line}>
                  <span>{W.line(y.line)}</span>
                  <bdi className={p.clip} title={y.text}>
                    {y.text}
                  </bdi>
                </li>
              ))}
            </ul>
          </div>
        ) : null}
      </Frame>
    );

  const groups = [
    { title: W.added, steps: plan.steps.filter((y) => y.to && !y.from) },
    { title: W.moved, steps: plan.steps.filter((y) => y.to && y.from) },
    { title: W.removed, steps: plan.steps.filter((y) => !y.to), note: <>{W.rest}{rest}</> },
  ].filter((y) => y.steps.length);
  const cut = isCut(host);
  return (
    <Frame
      title={running ? W.running(name) : W.reviewing(name)}
      tag={host.name}
      keep
      onClose={onClose}
      foot={
        running ? (
          <Button onClick={() => (stopped.current = true)}>{W.stop}</Button>
        ) : (
          <>
            <Totals plan={plan} total={namesOf(items, level).length} />
            {plan.steps.length ? (
              <>
                {sent ? <Button onClick={onClose}>{W.close}</Button> : null}
                <Button disabled={checking} onClick={back}>{W.back}</Button>
                <Button kind="primary" title={whyNot(sys)} disabled={held || checking || !canAct(sys)} onClick={() => void apply()}>
                  {sent ? W.retry(plan.steps.length) : W.apply(plan.steps.length)}
                </Button>
              </>
            ) : (
              <Button onClick={onClose}>{W.close}</Button>
            )}
          </>
        )
      }
    >
      <div ref={top} tabIndex={-1} className={p.report}>
        {running && sent ? (
          <>
            <progress max={sent.steps.length} value={sent.count} aria-label={W.running(name)} />
            <p className={p.lead}>
              {W.progress(sent.count, sent.steps.length)} <bdi className={p.sub}>{sent.site}</bdi>
            </p>
          </>
        ) : sent ? (
          <p className={p.lead} role="status">
            {plan.steps.length ? W.partly(sent.steps.length, done, plan.steps.length) : W.all}
          </p>
        ) : plan.steps.length ? null : (
          <p className={p.lead}>{W.nothing}</p>
        )}
        {/* 結果が分からなくても、読み直せば反映されたかが分かる */}
        {!failed?.unsure ? <Failed pc={pc} name={BULK} /> : x.error && sent ? <p className={p.stale}>{W.unsure(sent.site)}</p> : null}
        {cut || x.error ? <p className={p.stale}>{W.stale(x.error?.message ?? "")}</p> : null}
        {changed ? <p className={p.stale}>{W.changed}</p> : null}
        <Outside plan={plan} />
      </div>
      {running
        ? null
        : groups.map(({ title, steps, note }) => (
            <section key={title} className={p.changes}>
              <h3 className={p.subHead}>
                {title} <span className={p.sub}>{W.count(steps.length)}</span>
              </h3>
              {note ? <p className={p.note}>{note}</p> : null}
              <ul>
                {steps.map(({ site, from, to }) => (
                  <li key={site}>
                    <SiteIcon site={site} icons={icons} known={from !== null} />
                    <bdi>{site}</bdi>
                    {from && to ? (
                      <span className={p.sub}>
                        {GRADES[from].name} → {GRADES[to].name}
                      </span>
                    ) : null}
                  </li>
                ))}
              </ul>
            </section>
          ))}
    </Frame>
  );
}

/** 適用した後の件数と、変更の内訳 */
function Totals({ plan: { steps }, total }: { plan: Plan; total: number }) {
  const removed = steps.filter((x) => !x.to).length;
  const moved = steps.filter((x) => x.to && x.from).length;
  const added = steps.length - removed - moved;
  const parts = [[W.added, added], [W.moved, moved], [W.removed, removed]] as const;
  return (
    <p className={p.totals}>
      <b>{W.count(total + added + moved - removed)}</b>
      {parts.map(([name, n]) => (n ? <span key={name}>{name} {W.count(n)}</span> : null))}
    </p>
  );
}

/** 編集を始めた後に、ほかの画面や拡張で変わったもの */
const Outside = ({ plan: { joined, left } }: { plan: Plan }) =>
  joined.length || left.length ? (
    <div className={p.stale} role="status">
      {W.outside}
      {joined.length ? <p>{W.joined}{joined.join("、")}</p> : null}
      {left.length ? <p>{W.left}{left.join("、")}</p> : null}
    </div>
  ) : null;
