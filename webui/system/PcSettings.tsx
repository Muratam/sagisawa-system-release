/** 右の一覧で選んだ PC 操作の対象を、左の会話の場所に出す。ヘッダの 1 段は、左が設定のタブ、右が名前と今の状態（接続と停止は一覧の行だけでできる）。その下に対処の案内と、選んだタブの中身を置く: 「権限」と「割当」（開いているタブかウインドウの担当）。Computer Use の Child Session は「権限」の一番上。設定は操作先が持ち、選ぶとすぐに変わる */
import { Fragment, useEffect, useState } from "react";
import { PC_USER, appPermits, assignTabs, assignApps, chromePermits, getReceivers, getTabs, getApps, quitChildSession, turnChildSession, type PcChildSession, type PcChoice, type PcComputerUse, type PcConsent, type PcDefault, type PcLevel, type PcPermit, type PcPermits, type PcProfile, type PcReceiver, type PcStatus, type PermissionRequest } from "../core/api.ts";
import type { PcFeature } from "../core/place.ts";
import { Button } from "../shared/components/Button.tsx";
import { HostTag } from "../shared/components/Identity.tsx";
import { Select } from "../shared/components/Select.tsx";
import { Lamp } from "../shared/components/Status.tsx";
import { Tabs } from "../shared/components/Tabs.tsx";
import { Icon, type IconName } from "../shared/icons/Icon.tsx";
import { useHeld } from "../shared/useHeld.ts";
import { canAct, whyNot, type Host } from "./parts.tsx";
import { Act, Failed, MADE, StateNotes, chromeOf, shapeOf, usesApps, type OnView } from "./Pc.tsx";
import { BULK, SiteIcon, SiteLists, type Icons } from "./PcSites.tsx";
import { ATTACH_WORD, CHILD_SESSION_LOOKS, FEATURES, FREE_WORD, GRADES, HIDDEN_WORDS, LOOKUP_WORDS, PERMITS, chromeLook, computerUseLook, receiverOptions, siteUrl, webUrl, whoWord, windowGrade, type Grade, type Look } from "./pcTexts.ts";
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

/** 押すと、この画面を見ているブラウザの新しいタブで開く。開けない URL は文字のまま出す */
const WebLink = ({ url, children }: { url: string; children: string }) => {
  const href = webUrl(url);
  return href ? (
    <a className={p.link} href={href} target="_blank" rel="noopener noreferrer">
      {children}
    </a>
  ) : (
    children
  );
};
const SiteLink = ({ site }: { site: string }) => <WebLink url={siteUrl(site)}>{site}</WebLink>;

/** 許可の足りないものの名前を出す数。一括編集の後は、数百件になることがある */
const MISSING_SHOWN = 5;
const grantName = (x: PcProfile["missing_grants"][number]): React.ReactNode => (x.kind === "site" ? <SiteLink site={x.site ?? ""} /> : x.kind === "default" ? "未設定のサイト" : "閲覧履歴");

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
        x && !x.manageable ? "拡張機能が前の版なので、設定は変えられません。操作先の PC の会話か端末で sagisysctl chrome build を実行し、成功したら chrome://extensions で「鷺沢システム」を再読み込みしてください。" + (x.id ? "確認待ちには、「PC操作」の「確認待ち」で回答できます。" : "更新までは拡張機能で回答してください。") : null,
        x?.missing_grants.length ? (
          <span className={p.warn}>
            {x.missing_grants.slice(0, MISSING_SHOWN).map((y, i) => (
              <Fragment key={i}>
                {i ? "、" : null}
                <bdi>{grantName(y)}</bdi>
              </Fragment>
            ))}
            {x.missing_grants.length > MISSING_SHOWN ? `、ほか ${x.missing_grants.length - MISSING_SHOWN}件` : null}{" "}
            には Chrome の許可も必要です。操作先の Chrome で拡張「鷺沢システム」を開き、「Chrome で許可する」を押してください。
          </span>
        ) : null,
      ]}
    />
  );
  return id ? <Settings key={id} host={host} feature="chrome" profile={id} control={control} /> : control();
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
  const childSession = x.child_session ? <ChildSession host={host} childSession={x.child_session} held={held} onView={onView} /> : null;
  if (x.manageable) return <Settings host={host} feature="apps" control={control} top={childSession} tone={x.child_session ? CHILD_SESSION_LOOKS[x.child_session.state].tone : "off"} />;
  return (
    <>
      {control()}
      {childSession}
    </>
  );
}

/** Child Session の段。名前と状態のすぐ右に操作を続ける */
function ChildSession({ host, childSession, held, onView }: { host: Host; childSession: PcChildSession; held: boolean; onView: OnView }) {
  const look = CHILD_SESSION_LOOKS[childSession.state];
  const made = MADE.includes(childSession.state);
  return (
    <>
      <section className={p.acts} aria-label="Child Session">
        <div className={p.childSessionName}>
          <Icon name="screens" className={s.agentIcon} />
          <h3 className={p.subHead}>Child Session</h3>
          <State look={look} />
        </div>
        {childSession.state === "closed" ? (
          <Act host={host} name="child_session" what="Child Session を起動" held={held} send={(at) => turnChildSession(at, "open")}>
            開く
          </Act>
        ) : null}
        {made && childSession.visible !== true ? (
          <Act host={host} name="child_session" what="Child Session を表示" held={held} send={(at) => turnChildSession(at, "show")}>
            表示
          </Act>
        ) : null}
        {made && childSession.visible !== false ? (
          <Act host={host} name="child_session" what="Child Session を隠す" held={held} send={(at) => turnChildSession(at, "hide")}>
            隠す
          </Act>
        ) : null}
        {childSession.state === "signing" ? (
          <Act host={host} name="child_session" what="サインインを中止" send={(at) => quitChildSession(at, ["signing"])}>
            やめる
          </Act>
        ) : null}
        {made ? (
          <Button title={whyNot(host.sys)} disabled={held || !canAct(host.sys)} onClick={() => onView({ kind: "quit", machine: host.sys.machine })}>
            終了
          </Button>
        ) : null}
      </section>
      <Notes host={host} notes={[childSession.state === "signing" ? `${host.name}${look.note}` : look.note, childSession.detail]} failed={["child_session"]} />
    </>
  );
}

const options = <Id extends keyof typeof GRADES>(...ids: Id[]) => ids.map((id) => ({ id, ...GRADES[id] }));
const LEVELS = options<PcLevel>("deny", "read", "operate");
const DEFAULTS = options<PcDefault>("ask", "read", "operate");
const choices = (always: Grade): readonly ({ id: PcChoice } & Grade)[] => [...options("deny", "ask"), { id: "always", ...always }];
const LOOKUP_CHOICES = choices(GRADES.read);
const ATTACH_CHOICES = choices(GRADES.allow);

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

/** タブの並びを受け取り、ヘッダと案内を描く */
type ControlOf = (tabs: React.ReactNode) => React.ReactNode;
/** 1 つの対象。profile は Chrome だけ */
type PlaceOf = { host: Host; feature: PcFeature; profile?: string };

type SettingsTab = "permissions" | "assign";
const TAB_KEY = "sagisawa-system-pc-tab";
/** 選んだタブは、どのホストのどの対象にも共通の 1 つ。次に開いたときも同じにする */
const readTab = (): SettingsTab => {
  try {
    return localStorage.getItem(TAB_KEY) === "assign" ? "assign" : "permissions";
  } catch {
    return "permissions";
  }
};

/** 「権限」と「割当」。top は「権限」の一番上に置くもの（Child Session の段）で、tone はその状態。対処が要るときは「権限」のタブにも印を付け、「割当」を見ていても分かるようにする */
function Settings({ control, top, tone = "off", ...place }: PlaceOf & { control: ControlOf; top?: React.ReactNode; tone?: Look["tone"] }) {
  const [tab, setTab] = useState(readTab);
  const choose = (x: SettingsTab) => {
    setTab(x);
    try {
      localStorage.setItem(TAB_KEY, x);
    } catch {
      /* 保てなくても切り替える */
    }
  };
  const tabs = [
    { id: "permissions", label: "権限", alert: tone === "bad" ? "bad" : tone === "warn" ? "ask" : null },
    { id: "assign", label: "割当" },
  ] as const;
  const { host, feature, profile = "" } = place;
  return (
    <Tabs label={FEATURES[feature].name} tabs={tabs} selected={tab} onChange={choose} head={control} className={p.tabs}>
      {tab === "permissions" ? <Permissions {...place} top={top} /> : feature === "chrome" ? <TabList host={host} profile={profile} /> : <AppList host={host} />}
    </Tabs>
  );
}

const Ungranted = () => <span className={p.warn}>操作先の Chrome で拡張機能「鷺沢システム」を開き、「Chrome で許可する」を押してください。</span>;

/** hold の間は、前の値のままにする */
function useKept(value: string, hold: boolean): string {
  const [kept, setKept] = useState(value);
  if (!hold && kept !== value) setKept(value);
  return hold ? kept : value;
}

/** 一覧と未割当の取得の許可を先に置き、その下にサイトかアプリの許可を続ける */
function Permissions({ host, feature, profile = "", top }: PlaceOf & { top: React.ReactNode }) {
  const { pc } = host;
  const words = PERMITS[feature];
  const api = feature === "chrome" ? chromePermits(profile) : appPermits;
  // 一括編集の適用中は、書き込みの応答で今の許可が分かる。1 件ごとに読み直さず、終わってから 1 回だけ読む
  const bulk = pc.state.acting.includes(BULK);
  const x = useLoaded(useKept(`${keyOf(host)} ${profile}`, bulk), () => api.get(instanceOf(host)));
  const { data } = x;
  const ids = data?.items.map(api.idOf) ?? [];
  const held = useHeld(JSON.stringify(data?.items.map((y) => [api.idOf(y), y.level]))); // 許可を変えても、行が別の分類へ移ってずれる
  // 許可の表示と変更を待たせないように、別に読む
  const icons = useLoaded(useKept(JSON.stringify([instanceOf(host), profile, ids]), bulk), async (): Promise<Icons> => ({ asked: new Set(ids), found: new Map(ids.length ? (await api.getIcons(instanceOf(host))).map((y) => [api.idOf(y), y.icon]) : []) }));
  const off = { disabled: !canAct(host.sys) || pc.state.acting.includes(KEY), title: whyNot(host.sys), operateHint: words.operateHint };
  const change = (send: (instance: string) => Promise<PcPermits>) => void x.write(pc, KEY, "許可を変更", send);
  const consent = (name: string, now: PcConsent, options: typeof LOOKUP_CHOICES, send: (instance: string, choice: PcChoice) => Promise<PcPermits>) => (
    <Permit key={name} off={off} name={name} options={options} value={now.choice} onChange={(choice) => change((at) => send(at, choice))}>
      {now.choice !== "deny" && !now.granted ? <Ungranted /> : null}
    </Permit>
  );
  const row = (y: PcPermit) => {
    const id = api.idOf(y);
    return (
      <li key={id} className={p.row}>
        <Level off={off} held={held} name={y.name ?? id} icon={y.site ? <SiteIcon site={id} icons={icons} /> : <ItemIcon src={icons.data?.found.get(id)} feature={feature} />} shown={y.site ? <SiteLink site={y.site} /> : <span title={y.origin}>{y.name}</span>} level={y.level} onChange={(next) => change((at) => api.setItem(at, id, next))}>
          {y.level !== "deny" && y.granted === false ? <Ungranted /> : null}
        </Level>
      </li>
    );
  };
  return (
    <div className={p.panel}>
      {top}
      <Loading host={host} x={x} />
      {data ? (
        <>
          {words.lookups.map((name) => {
            const now = data.lookup[name];
            return now ? consent(LOOKUP_WORDS[name], now, LOOKUP_CHOICES, (at, choice) => api.setLookup(at, name, choice)) : null;
          })}
          {consent(ATTACH_WORD, data.attach, ATTACH_CHOICES, api.setAttach)}
          <h3 className={p.subHead}>{words.title}</h3>
          <Permit off={off} name={words.rest} options={DEFAULTS} value={data.default_level} onChange={(level) => change((at) => api.setDefault(at, level))}>
            {data.default_level !== "ask" && data.default_granted === false ? <Ungranted /> : null}
          </Permit>
          {profile ? (
            <SiteLists
              host={host}
              api={api}
              x={x}
              data={data}
              icons={icons}
              row={row}
              none={words.none}
              rest={
                <>
                  <GradeMark grade={GRADES[data.default_level]} />
                  {data.default_level !== "ask" && data.default_granted === false ? <> <Ungranted /></> : null}
                </>
              }
            />
          ) : (
            <>
              <ul className={p.list}>{data.items.map(row)}</ul>
              {data.items.length ? null : <p className={p.note}>{words.none}</p>}
            </>
          )}
        </>
      ) : null}
    </div>
  );
}

/** タブ・サイト・アプリのアイコン（src は data: の URL）。なければ機能の絵 */
const ItemIcon = ({ src, feature }: { src: string | null | undefined; feature: PcFeature }) => (src ? <img src={src} alt="" className={p.itemIcon} /> : <Icon name={FEATURES[feature].icon} className={p.itemIcon} />);

type Off = { disabled: boolean; title: string | undefined; operateHint: string };

type PermitOf<Id extends string> = { off: Off; name: string; icon?: React.ReactNode; shown?: React.ReactNode; label?: string; options: readonly ({ id: Id } & Grade)[]; value: Id; onChange: (id: Id) => void; clear?: React.ReactNode; children?: React.ReactNode };

/** 「権限」の 1 行。左から、選ぶ欄・設定を消すボタン（clear）・アイコン（icon）・名前（shown は名前をリンクなどで見せるとき）と添える表示（children）。clear と icon は、なければ空ける */
const Permit = <Id extends string>({ off, name, icon, shown = name, label = name, options, value, onChange, clear, children }: PermitOf<Id>) => {
  const now = options.find((x) => x.id === value);
  return (
    <div className={p.permit} style={{ "--grade": now?.color } as React.CSSProperties}>
      <Select disabled={off.disabled} title={off.title ?? (options.some((x) => x.id === "operate") ? off.operateHint : undefined)} bare label={label} icon={now?.icon} options={options} value={value} onChange={onChange} />
      {clear}
      {icon}
      <div className={p.askText}>
        <bdi>{shown}</bdi>
        {children}
      </div>
    </div>
  );
};

/** サイトかアプリ 1 つの許可。設定を消すと null */
const Level = ({ off, held, name, icon, shown, level, onChange, children }: { off: Off; held: boolean; name: string; icon: React.ReactNode; shown?: React.ReactNode; level: PcLevel; onChange: (level: PcLevel | null) => void; children: React.ReactNode }) => (
  <Permit
    off={off}
    name={name}
    icon={icon}
    shown={shown}
    label={`${name} の許可`}
    options={LEVELS}
    value={level}
    onChange={onChange}
    clear={<Button small kind="quiet" icon="trash" title={off.title ?? "設定を消す"} aria-label={`${name} の設定を消す`} disabled={off.disabled || held} onClick={() => onChange(null)} />}
  >
    {children}
  </Permit>
);

/** タブかウインドウの 1 行。icon は絵の data: の URL（操作先が前の版なら undefined）、locked は渡せない理由 */
type Item = { id: string; title: string; sub: string; marks: readonly (string | Grade)[]; holder: PcReceiver | null; icon: string | null | undefined; locked?: string };

const GradeMark = ({ grade }: { grade: Grade }) => (
  <>
    <Icon name={grade.icon} className={p.gradeIcon} />
    {grade.name}
  </>
);

/** 検索と、担当の変更。行は左から、担当を選ぶ欄・アイコン（なければ機能の絵）・題名。渡す先は操作先のホストから見た会話 */
function Assign({ host, feature, x, items, empty, search, assign }: { host: Host; feature: PermissionRequest["feature"]; x: Pick<Loaded<unknown>, "data" | "error" | "reload">; items: readonly Item[]; empty: string; search: string; assign: (id: string, to: string) => Promise<boolean> }) {
  const { pc, sys } = host;
  const [query, setQuery] = useState("");
  const receivers = useLoaded(`${instanceOf(host)} ${feature}`, () => getReceivers(instanceOf(host), feature));
  const word = query.trim().toLowerCase();
  const shown = items.filter((y) => !word || [y.title, y.sub, y.holder ? whoWord(y.holder) : FREE_WORD].some((z) => z.toLowerCase().includes(word)));
  const list = receivers.data?.items ?? [];
  const away = receivers.data?.unavailable_hosts ?? [];
  const rows = shown.map((y) => ({ ...y, options: receiverOptions(list, y.holder) }));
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
          {rows.map(({ id, title, sub, marks, holder, icon, locked, options }) => (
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
                <ItemIcon src={icon} feature={feature === "chrome" ? "chrome" : "apps"} />
                <div className={p.askText}>
                  <bdi className={p.clip} title={title}>
                    {title || "題名なし"}
                  </bdi>
                  <bdi className={`${p.sub} ${p.clip}`} title={sub}>
                    {feature === "chrome" ? <WebLink url={sub}>{sub}</WebLink> : sub}
                  </bdi>
                  {marks.length ? (
                    <span className={p.sub}>
                      {marks.map((x, i) => (
                        <Fragment key={i}>
                          {i ? " · " : null}
                          {typeof x === "string" ? x : <GradeMark grade={x} />}
                        </Fragment>
                      ))}
                    </span>
                  ) : null}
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
  const items = (x.data ?? []).map(({ id, title, url, active, pinned, audible, holder, icon }): Item => ({ id, title, sub: url, marks: [active ? "表示中" : "", pinned ? "固定" : "", audible ? "音を再生中" : ""].filter(Boolean), holder, icon }));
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

function AppList({ host }: { host: Host }) {
  const x = useLoaded(keyOf(host), () => getApps(instanceOf(host)));
  const items = (x.data ?? []).map(
    ({ id, name, title, child_session: childSession, permission, hidden, holder, icon }): Item => ({
      id,
      title,
      sub: name,
      marks: [windowGrade(permission), childSession ? "Child Session" : "", typeof hidden === "string" ? (HIDDEN_WORDS[hidden] ?? "非表示") : ""].filter(Boolean),
      holder,
      icon,
      ...(permission === "closed" ? { locked: windowGrade(permission).name } : {}),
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
      assign={(id, to) => x.write(host.pc, KEY, "担当を変更", (at) => assignApps(at, [id], to))}
    />
  );
}
