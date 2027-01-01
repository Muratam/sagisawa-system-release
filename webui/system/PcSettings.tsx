/** 右の一覧で選んだ PC 操作の対象を、左の会話の場所に出す。ヘッダの 1 段は、左が設定のタブ、右が名前と今の状態（接続と停止は一覧の行だけでできる）。その下に対処の案内と、選んだタブの中身を置く: Chrome（権限・タブ）、Computer Use（権限・アプリ（開いているウインドウの担当）。裏の画面は「権限」の一番上）。設定は操作先が持ち、選ぶとすぐに変わる */
import { useEffect, useState } from "react";
import { PC_USER, assignTabs, assignWindows, getApps, getReceivers, getSites, getTabs, getWindows, quitBack, setApp, setAppDefault, setLookup, setSite, setSiteDefault, turnBack, type PcBack, type PcChoice, type PcComputerUse, type PcDefault, type PcLevel, type PcLookup, type PcProfile, type PcReceiver, type PcStatus, type PermissionRequest } from "../core/api.ts";
import type { PcFeature } from "../core/session.ts";
import { Button } from "../shared/components/Button.tsx";
import { HostTag } from "../shared/components/Identity.tsx";
import { Select } from "../shared/components/Select.tsx";
import { Lamp } from "../shared/components/Status.tsx";
import { Tabs } from "../shared/components/Tabs.tsx";
import { Icon, type IconName } from "../shared/icons/Icon.tsx";
import { useHeld } from "../shared/useHeld.ts";
import { canAct, whyNot, type Host } from "./parts.tsx";
import { Act, Failed, MADE, StateNotes, chromeOf, shapeOf, usesApps, type OnView } from "./Pc.tsx";
import { BACK_LOOKS, FEATURES, FREE_WORD, GRADE_WORDS, HIDDEN_WORDS, LOOKUP_WORDS, OPERATE_HINT, PERMISSION_WORDS, chromeLook, computerUseLook, receiverOptions, whoWord, type Look } from "./pcTexts.ts";
import { useLoaded, type Loaded } from "./usePcData.ts";
import s from "./system.module.css";
import p from "./pc.module.css";

/** 左に出す設定の画面（machine・feature・profile は pcSettingsOf のもの）。対象を替えたら、前の内容を残さないように key で作り直す */
export function PcSettings({ hosts, machine, feature, profile, onView }: { hosts: readonly Host[]; machine: string; feature: PcFeature; profile: string; onView: OnView }) {
  const host = hosts.find((h) => h.sys.machine === machine);
  if (!host) return <div className={s.blank}>{machine} は登録されていない。</div>;
  return <Target host={host} feature={feature} profile={profile} onView={onView} />;
}

function Target({ host, feature, profile, onView }: { host: Host; feature: PcFeature; profile: string; onView: OnView }) {
  const { status } = host.pc.state;
  const held = useHeld(shapeOf(host));
  const name = (feature === "chrome" && chromeOf(status, profile)?.name) || FEATURES[feature].name;
  const head = { host, icon: FEATURES[feature].icon, name };
  return (
    <div className={s.scroller}>
      <article className={p.settings} aria-label={`${host.name} の ${name}`}>
        {!status ? (
          <>
            <Head {...head} />
            <StateNotes host={host} cut="" />
          </>
        ) : feature === "chrome" ? (
          <ChromeTarget head={head} status={status} profile={profile} />
        ) : !usesApps(status.computer_use) ? (
          <>
            <Head {...head} />
            <p className={p.note}>{host.name} では使えません。</p>
          </>
        ) : (
          <AppTarget head={head} x={status.computer_use} held={held} onView={onView} />
        )}
      </article>
    </div>
  );
}

type HeadOf = { host: Host; icon: IconName; name: string };

/** ヘッダの 1 段。tabs は設定のタブで、children は状態。狭いと名前、状態の順に文字を隠す（読み上げには残す） */
const Head = ({ host, icon, name, tabs, children }: HeadOf & { tabs?: React.ReactNode; children?: React.ReactNode }) => (
  <header className={p.settingsHead}>
    {tabs}
    <div className={p.target}>
      <Icon name={icon} className={s.agentIcon} />
      <h2 className={`${p.subHead} ${p.roomy}`}>{name}</h2>
      <HostTag name={host.name} />
      {children}
    </div>
  </header>
);

const State = ({ look }: { look: Look }) => (
  <p className={p.state} data-tone={look.tone} title={look.word}>
    <Lamp tone={look.tone} className={p.lamp} />
    <span>{look.word}</span>
  </p>
);

/** 対処が要るときの案内と、操作の失敗（failed は操作の名前） */
const Notes = ({ host, notes, failed = [] }: { host: Host; notes: readonly React.ReactNode[]; failed?: readonly string[] }) => (
  <>
    {notes.map((x, i) => (x ? <p key={i} className={p.note}>{x}</p> : null))}
    {failed.map((name) => (
      <Failed key={name} pc={host.pc} name={name} />
    ))}
  </>
);

/** ヘッダと、その下の案内 */
function Control({ head, tabs, look, notes }: { head: HeadOf; tabs: React.ReactNode; look: Look; notes: readonly React.ReactNode[] }) {
  const { host } = head;
  return (
    <>
      <Head {...head} tabs={tabs}>
        <State look={look} />
      </Head>
      <StateNotes host={host} cut={`${host.name} との接続が切れました。切断前の内容を表示しています。再接続するまで変更できません。`} />
      <Notes host={host} notes={[look.note, ...notes]} />
    </>
  );
}

const grantName = (x: PcProfile["missing_grants"][number]): string => (x.kind === "site" ? (x.site ?? "") : x.kind === "default" ? "未設定のサイト" : "閲覧履歴");

function ChromeTarget({ head, status, profile }: { head: HeadOf; status: PcStatus; profile: string }) {
  const { host } = head;
  const x = chromeOf(status, profile);
  const id = x?.manageable ? x.id : null;
  const control = (tabs?: React.ReactNode) => (
    <Control
      head={head}
      tabs={tabs}
      look={chromeLook(x)}
      notes={[
        x?.detail,
        x && !x.manageable ? "拡張機能が前の版なので、設定は変えられません。操作先の PC の端末で sagisysctl chrome install を実行し、成功したら chrome://extensions で「鷺沢システム」を再読み込みしてください。更新までは拡張機能で回答してください。" : null,
        x?.missing_grants.length ? (
          <span className={p.warn}>
            <bdi>{x.missing_grants.map(grantName).join("、")}</bdi> には Chrome の許可も必要です。操作先の Chrome で拡張「鷺沢システム」を開き、「Chrome で許可する」を押してください。
          </span>
        ) : null,
      ]}
    />
  );
  return id ? <ChromeSettings key={id} host={host} profile={id} control={control} /> : control();
}

function AppTarget({ head, x, held, onView }: { head: HeadOf; x: PcComputerUse; held: boolean; onView: OnView }) {
  const { host } = head;
  const look = computerUseLook(x);
  const control = (tabs?: React.ReactNode) => (
    <Control
      head={head}
      tabs={tabs}
      look={look}
      notes={[look.tone === "bad" && !look.note ? x.reason : null, x.manageable || x.state === "starting" ? null : "操作プログラムとつながっていないので、設定は変えられません。停止は、次に起動したときにも効きます。"]}
    />
  );
  const back = x.back ? <Back host={host} back={x.back} held={held} onView={onView} /> : null;
  if (x.manageable) return <AppSettings host={host} control={control} back={back} tone={x.back ? BACK_LOOKS[x.back.state].tone : "off"} />;
  return (
    <>
      {control()}
      {back}
    </>
  );
}

/** 裏の画面の段。名前と状態のすぐ右に操作を続ける */
function Back({ host, back, held, onView }: { host: Host; back: PcBack; held: boolean; onView: OnView }) {
  const look = BACK_LOOKS[back.state];
  const made = MADE.includes(back.state);
  return (
    <>
      <section className={p.acts} aria-label="裏の画面">
        <div className={p.backName}>
          <h3 className={p.subHead}>裏の画面</h3>
          <State look={look} />
        </div>
        {back.state === "closed" ? (
          <Act host={host} name="back" what="裏の画面を起動" held={held} send={(at) => turnBack(at, "open")}>
            開く
          </Act>
        ) : null}
        {made && back.visible !== true ? (
          <Act host={host} name="back" what="裏の画面を表示" held={held} send={(at) => turnBack(at, "show")}>
            表示
          </Act>
        ) : null}
        {made && back.visible !== false ? (
          <Act host={host} name="back" what="裏の画面を隠す" held={held} send={(at) => turnBack(at, "hide")}>
            隠す
          </Act>
        ) : null}
        {back.state === "signing" ? (
          <Act host={host} name="back" what="サインインを中止" send={(at) => quitBack(at, ["signing"])}>
            やめる
          </Act>
        ) : null}
        {made ? (
          <Button title={whyNot(host.sys)} disabled={held || !canAct(host.sys)} onClick={() => onView({ kind: "quit", machine: host.sys.machine })}>
            終了
          </Button>
        ) : null}
      </section>
      <Notes host={host} notes={[back.state === "signing" ? `${host.name}${look.note}` : look.note, back.detail]} failed={["back"]} />
    </>
  );
}

const options = <Id extends keyof typeof GRADE_WORDS>(...ids: Id[]) => ids.map((id) => ({ id, name: GRADE_WORDS[id] }));
const LEVELS = options<PcLevel>("deny", "read", "operate");
const SITE_DEFAULTS = options<PcDefault>("ask", "read", "operate");
const APP_DEFAULTS = options<PcDefault>("ask", "read");
const CHOICES: readonly { id: PcChoice; name: string }[] = [...options("deny", "ask"), { id: "always", name: GRADE_WORDS.read }];
const LOOKUPS: readonly PcLookup[] = ["tab_list", "history"];

/** 変更の失敗を出す名前。設定の画面の中で 1 つだけ */
const KEY = "settings";
const instanceOf = (host: Host): string => host.sys.state.status?.instance ?? "";
/** ほかの画面や Chrome での変更にも付いていくように、状態が変わるたびに読み直す */
const keyOf = (host: Host): string => `${instanceOf(host)} ${host.pc.state.status?.revision ?? ""}`;

/** 読んだものの上に出す、失敗・読み込み中・古いことの知らせ。変更の失敗は、タブを替えるか閉じると消す（ほかの設定に残さない） */
function Loading({ host, x }: { host: Host; x: Pick<Loaded<unknown>, "data" | "error" | "reload"> }) {
  const { clear } = host.pc;
  useEffect(() => () => clear(KEY), [clear]);
  return (
    <>
      <Failed pc={host.pc} name={KEY} />
      {x.error ? (
        <div className={p.tools}>
          <p className={p.stale}>
            {x.data ? "更新できませんでした。前回の内容を表示しています" : "読み込めませんでした"}（{x.error.message}）。
          </p>
          <Button small onClick={x.reload}>
            読み直す
          </Button>
        </div>
      ) : x.data ? null : (
        <p className={p.note}>読み込み中…</p>
      )}
    </>
  );
}

const CHROME_TABS = [
  { id: "permissions", label: "権限" },
  { id: "tabs", label: "タブ" },
] as const;

/** タブの並びを受け取り、ヘッダと案内を描く */
type ControlOf = (tabs: React.ReactNode) => React.ReactNode;

function ChromeSettings({ host, profile, control }: { host: Host; profile: string; control: ControlOf }) {
  const [tab, setTab] = useState<(typeof CHROME_TABS)[number]["id"]>("permissions");
  return (
    <Tabs label="Chrome" tabs={CHROME_TABS} selected={tab} onChange={setTab} head={control} className={p.tabs}>
      {tab === "tabs" ? <TabList host={host} profile={profile} /> : <Permissions host={host} profile={profile} />}
    </Tabs>
  );
}

const Ungranted = () => <span className={p.warn}>操作先の Chrome で拡張機能「鷺沢システム」を開き、「Chrome で許可する」を押してください。</span>;

/** 全タブ一覧と閲覧履歴の許可を先に置き、その下にサイトの許可を続ける */
function Permissions({ host, profile }: { host: Host; profile: string }) {
  const { pc } = host;
  const x = useLoaded(`${keyOf(host)} ${profile}`, () => getSites(instanceOf(host), profile));
  const held = useHeld(JSON.stringify(x.data?.items.map((y) => y.site)));
  const { data, write } = x;
  const off = { disabled: !canAct(host.sys) || pc.state.acting.includes(KEY), title: whyNot(host.sys) };
  return (
    <div className={p.panel}>
      <Loading host={host} x={x} />
      {data ? (
        <>
          {LOOKUPS.map((name) => (
            <Permit key={name} off={off} name={LOOKUP_WORDS[name]} options={CHOICES} value={data.lookup[name].choice} onChange={(choice) => void write(pc, KEY, "許可を変更", (at) => setLookup(at, profile, name, choice))}>
              {data.lookup[name].choice !== "deny" && !data.lookup[name].granted ? <Ungranted /> : null}
            </Permit>
          ))}
          <h3 className={p.subHead}>サイトの許可</h3>
          <Permit off={off} name="未設定のサイト" options={SITE_DEFAULTS} value={data.default_level} onChange={(level) => void write(pc, KEY, "許可を変更", (at) => setSiteDefault(at, profile, level))}>
            {data.default_level !== "ask" && !data.default_granted ? <Ungranted /> : null}
          </Permit>
          <ul className={p.list}>
            {data.items.map(({ site, level, granted }) => (
              <li key={site} className={p.row}>
                <Level off={off} held={held} name={site} level={level} onChange={(next) => void write(pc, KEY, "許可を変更", (at) => setSite(at, profile, site, next))}>
                  {level !== "deny" && !granted ? <Ungranted /> : null}
                </Level>
              </li>
            ))}
          </ul>
          {data.items.length ? null : <p className={p.note}>個別に設定したサイトはありません。</p>}
        </>
      ) : null}
    </div>
  );
}

type Off = { disabled: boolean; title: string | undefined };

type PermitOf<Id extends string> = { off: Off; name: string; label?: string; options: readonly { id: Id; name: string }[]; value: Id; onChange: (id: Id) => void; clear?: React.ReactNode; children?: React.ReactNode };

/** 「権限」の 1 行。左から、選ぶ欄・設定を消すボタン（clear。なければ空ける）・名前と添える表示（children） */
const Permit = <Id extends string>({ off, name, label = name, options, value, onChange, clear, children }: PermitOf<Id>) => (
  <div className={p.permit}>
    <Select {...off} title={off.title ?? (options.some((x) => x.id === "operate") ? OPERATE_HINT : undefined)} bare label={label} options={options} value={value} onChange={onChange} />
    {clear}
    <div className={p.askText}>
      <bdi>{name}</bdi>
      {children}
    </div>
  </div>
);

/** サイトかアプリ 1 つの許可。設定を消すと null */
const Level = ({ off, held, name, level, onChange, children }: { off: Off; held: boolean; name: string; level: PcLevel; onChange: (level: PcLevel | null) => void; children: React.ReactNode }) => (
  <Permit
    off={off}
    name={name}
    label={`${name} の許可`}
    options={LEVELS}
    value={level}
    onChange={onChange}
    clear={<Button small kind="quiet" icon="trash" title={off.title ?? "設定を消す"} aria-label={`${name} の設定を消す`} disabled={off.disabled || held} onClick={() => onChange(null)} />}
  >
    {children}
  </Permit>
);

/** タブかウインドウの 1 行。locked は渡せない理由 */
type Item = { id: string; title: string; sub: string; marks: readonly string[]; holder: PcReceiver | null; locked?: string };

/** 検索と、担当の変更。行は左から、担当を選ぶ欄・題名。渡す先は操作先のホストから見た会話 */
function Assign({ host, feature, x, items, empty, search, assign }: { host: Host; feature: PermissionRequest["feature"]; x: Pick<Loaded<unknown>, "data" | "error" | "reload">; items: readonly Item[]; empty: string; search: string; assign: (id: string, to: string) => Promise<boolean> }) {
  const { pc, sys } = host;
  const [query, setQuery] = useState("");
  const receivers = useLoaded(`${instanceOf(host)} ${feature}`, () => getReceivers(instanceOf(host), feature));
  const word = query.trim().toLowerCase();
  const shown = items.filter((y) => !word || [y.title, y.sub, y.holder ? whoWord(y.holder) : FREE_WORD].some((z) => z.toLowerCase().includes(word)));
  const list = receivers.data?.items ?? [];
  const away = receivers.data?.unavailable_hosts ?? [];
  const rows = shown.map((y) => ({ ...y, options: receiverOptions([...(y.holder && !list.some((z) => z.id === y.holder?.id) ? [y.holder] : []), ...list]) }));
  const wide = rows.some((y) => y.options.some((z) => z.wide && z.id === y.holder?.id));
  const change = async (id: string, to: string) => {
    if (!(await assign(id, to))) receivers.reload();
  };
  return (
    <div className={p.panel}>
      <input type="search" className={p.search} placeholder={search} aria-label={search} value={query} onChange={(e) => setQuery(e.target.value)} />
      <Loading host={host} x={x} />
      {receivers.error ? (
        <div className={p.tools}>
          <p className={p.stale}>担当にできる会話を取得できませんでした（{receivers.error.message}）。</p>
          <Button small onClick={receivers.reload}>
            読み直す
          </Button>
        </div>
      ) : null}
      {away.length ? <p className={p.stale}>{away.join("、")} の会話を取得できませんでした。</p> : null}
      {x.data ? (
        <ul className={p.list} data-wide={wide}>
          {rows.map(({ id, title, sub, marks, holder, locked, options }) => (
            <li key={id} className={p.row}>
              <div className={p.assign}>
                <Select
                  bare
                  label={`「${title || sub}」の担当`}
                  title={locked ?? whyNot(sys) ?? (holder ? whoWord(holder) : undefined)}
                  disabled={!!locked || !canAct(sys) || pc.state.acting.includes(KEY)}
                  options={[{ id: PC_USER, name: FREE_WORD }, ...options]}
                  value={holder?.id ?? PC_USER}
                  onChange={(to) => void change(id, to)}
                />
                <div className={p.askText}>
                  <bdi className={p.clip} title={title}>
                    {title || "題名なし"}
                  </bdi>
                  <bdi className={`${p.sub} ${p.clip}`} title={sub}>
                    {sub}
                  </bdi>
                  {marks.length ? <span className={p.sub}>{marks.join(" · ")}</span> : null}
                </div>
              </div>
            </li>
          ))}
        </ul>
      ) : null}
      {x.data && !shown.length ? <p className={p.note}>{items.length ? "検索条件に合う項目はありません。" : empty}</p> : null}
    </div>
  );
}

function TabList({ host, profile }: { host: Host; profile: string }) {
  const x = useLoaded(`${keyOf(host)} ${profile}`, () => getTabs(instanceOf(host), profile));
  const items = (x.data ?? []).map(({ id, title, url, active, pinned, audible, holder }): Item => ({ id, title, sub: url, marks: [active ? "表示中" : "", pinned ? "固定" : "", audible ? "音を再生中" : ""].filter(Boolean), holder }));
  return (
    <Assign
      host={host}
      feature="chrome"
      x={x}
      items={items}
      search="タブを検索"
      empty="開いているタブはありません。"
      assign={(id, to) => x.write(host.pc, KEY, "担当を変更", (at) => assignTabs(at, profile, [id], to))}
    />
  );
}

/** back は裏の画面の段で、tone はその状態。対処が要るときは「権限」のタブにも印を付け、「アプリ」を見ていても分かるようにする */
function AppSettings({ host, control, back, tone }: { host: Host; control: ControlOf; back: React.ReactNode; tone: Look["tone"] }) {
  const [tab, setTab] = useState<"permissions" | "windows">("permissions");
  const tabs = [
    { id: "permissions", label: "権限", alert: tone === "bad" ? "bad" : tone === "warn" ? "ask" : null },
    { id: "windows", label: "アプリ" },
  ] as const;
  return (
    <Tabs label="ComputerUse" tabs={tabs} selected={tab} onChange={setTab} head={control} className={p.tabs}>
      {tab === "permissions" ? <Apps host={host} back={back} /> : <WindowList host={host} />}
    </Tabs>
  );
}

function Apps({ host, back }: { host: Host; back: React.ReactNode }) {
  const { pc } = host;
  const x = useLoaded(keyOf(host), () => getApps(instanceOf(host)));
  const held = useHeld(JSON.stringify(x.data?.items.map((y) => y.id)));
  const { data, write } = x;
  const off = { disabled: !canAct(host.sys) || pc.state.acting.includes(KEY), title: whyNot(host.sys) };
  return (
    <div className={p.panel}>
      {back}
      <Loading host={host} x={x} />
      {data ? (
        <>
          <Permit off={off} name="未設定のアプリ" options={APP_DEFAULTS} value={data.default_level} onChange={(level) => void write(pc, KEY, "許可を変更", (at) => setAppDefault(at, level))} />
          <ul className={p.list}>
            {data.items.map(({ id, name, origin, level }) => (
              <li key={id} className={p.row}>
                <Level off={off} held={held} name={name} level={level} onChange={(next) => void write(pc, KEY, "許可を変更", (at) => setApp(at, id, next))}>
                  <bdi className={p.origin}>{origin}</bdi>
                </Level>
              </li>
            ))}
          </ul>
          {data.items.length ? null : <p className={p.note}>個別に設定したアプリはありません。</p>}
        </>
      ) : null}
    </div>
  );
}

function WindowList({ host }: { host: Host }) {
  const x = useLoaded(keyOf(host), () => getWindows(instanceOf(host)));
  const items = (x.data ?? []).map(
    ({ id, app, title, back, permission, hidden, holder }): Item => ({
      id,
      title,
      sub: app,
      marks: [back ? "裏の画面" : "", typeof hidden === "string" ? (HIDDEN_WORDS[hidden] ?? "非表示") : "", PERMISSION_WORDS[permission] ?? "未設定のアプリ"].filter(Boolean),
      holder,
      ...(permission === "closed" ? { locked: "AI に渡せないアプリ" } : {}),
    }),
  );
  return (
    <Assign
      host={host}
      feature="computer_use"
      x={x}
      items={items}
      search="アプリを検索"
      empty="開いているアプリはありません。"
      assign={(id, to) => x.write(host.pc, KEY, "担当を変更", (at) => assignWindows(at, [id], to))}
    />
  );
}
