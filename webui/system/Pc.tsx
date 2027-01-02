/**
 * 右の欄の「PC 操作」: 全部のホストの Chrome と Computer Use（連携中）、配信中、確認待ち。連携中の行では接続と停止だけができ、行を押すと、状態の説明と設定を左の会話の場所（PcSettings.tsx）に開く。操作と終了の確認は PcDialog.tsx で開く。
 * 会話・ページの題名と確認の内容は相手が決めた文なので、いつも文字として出す
 */
import { answerPcAsk, getStreams, linkChrome, linkComputerUse, stopAppStreams, stopTabStream, type PcAnswer, type PcAsk, type PcChildSession, type PcComputerUse, type PcLink, type PcStatus, type Stream } from "../core/api.ts";
import { awaitedAsks, needsWord } from "../core/model.ts";
import type { Pc } from "../core/pc.ts";
import { pcSettingsId, pcSettingsOf, type PcFeature } from "../core/place.ts";
import { Button } from "../shared/components/Button.tsx";
import { HostTag } from "../shared/components/Identity.tsx";
import { Lamp } from "../shared/components/Status.tsx";
import { Icon } from "../shared/icons/Icon.tsx";
import { useHeld } from "../shared/useHeld.ts";
import { clockWhen } from "./chats.ts";
import { useMinute } from "./Lists.tsx";
import { canAct, isCut, pressable, whyNot, type Host } from "./parts.tsx";
import { APP_PERMISSIONS, BLACKOUT_WORDS, CHILD_SESSION_LOOKS, FEATURES, LASTING, LIVE_WORD, answerWord, chromeLook, computerUseLook, denyNote, whoWord, type Look } from "./pcTexts.ts";
import { useLoaded } from "./usePcData.ts";
import s from "./system.module.css";
import p from "./pc.module.css";

/** 開いているダイアログ。machine は操作先のホスト（このホストなら ""）で、この画面から届かなければ null。ask の request は、id が確認の id でなく、依頼した会話の側の番号（PermissionRequest の id）か */
export type PcView =
  | { kind: "ask"; machine: string | null; host: string; request: boolean; id: string }
  | { kind: "quit"; machine: string };
export type OnView = (view: PcView) => void;
/** opened は左に開いているもの、onSettings は設定を左に開く（どちらも番号は pcSettingsId） */
type ToSettings = { opened: string | null; onSettings: (id: string) => void };

export const usesApps = ({ state }: PcComputerUse): boolean => state !== "unsupported" && state !== "unassigned";
/** 出すもののあるホストか。まだ分からないものは出す */
const shownHost = ({ pc: { state } }: Host): boolean => !state.status || state.status.chrome.supported || usesApps(state.status.computer_use);
/** 管理に答えられる Chrome。name は 2 つ以上のときに見分ける名前 */
export const profilesOf = (status: PcStatus | null) => {
  const { profiles = [] } = status?.chrome ?? {};
  return profiles.map((x, i) => ({ ...x, name: profiles.length > 1 ? `Chrome ${i + 1}` : "Chrome" }));
};
/** 設定の画面の番号にある Chrome。"" は、開いたときに番号が分からなかったもの（未接続か前の版）で、つながれば先頭のものにする */
export const chromeOf = (status: PcStatus | null, id: string) => {
  const list = profilesOf(status);
  return list.find((x) => (x.id ?? "") === id) ?? (id ? undefined : list[0]);
};
/** Child Session の中でアプリが動いているかもしれず、終えるときに確かめる状態 */
export const MADE: readonly PcChildSession["state"][] = ["starting", "open", "waiting", "failed", "stuck"];
export const askKey = (id: string) => `ask:${id}`;
/** 読めているのに最新と確かめられないか */
const isStale = (host: Host): boolean => !isCut(host) && !!host.pc.state.error;
/** 形を決めるもの。変わった直後に押し間違えないよう useHeld に渡す。配信を見るたびに替わる時刻は除く */
export const shapeOf = (host: Host): string => {
  const { state } = host.pc;
  return JSON.stringify([isCut(host), state.status && { ...state.status, revision: 0 }, state.old, state.error?.message, Object.keys(state.failed)], (key, x: unknown) => (key === "seen_at" ? undefined : x));
};
const stateWord = (host: Host): string => (isCut(host) ? "切断中" : isStale(host) ? "最新か不明" : "");

export function PcPane({ hosts, onView, ...to }: { hosts: readonly Host[]; onView: OnView } & ToSettings) {
  const list = hosts.filter(shownHost);
  const asks = hosts.flatMap((host) => (host.pc.state.status?.asks ?? []).map((ask) => ({ host, ask })));
  const count = hosts.reduce((n, { pc }) => n + awaitedAsks(pc).length, 0);
  const now = useMinute();
  const streams = useStreams(hosts, now);
  // 上の欄の行や配信の見出しが増減すると下のボタンがずれるので、全部のホストの分と、後から届く配信の名前を入れる
  const held = useHeld([...hosts.map(shapeOf), ...streams.groups.map((x) => `${x.name}:${x.rows.length}`), `history:${streams.kept.length}`].join(" "));
  const known = list.every((h) => h.pc.state.status || h.pc.state.old);
  return (
    <div className={p.pane}>
      <section className={p.group} aria-label="連携中">
        <h3 className={p.title}>連携中</h3>
        {list.length ? (
          <ul className={p.list}>
            {list.map((host) => (
              <Entries key={host.sys.machine} host={host} held={held} {...to} />
            ))}
          </ul>
        ) : (
          <p className={p.note}>PC操作を使えるホストはありません。</p>
        )}
      </section>
      <Streams hosts={hosts} {...streams} held={held} now={now} />
      <section className={p.group} aria-label="確認待ち">
        <h3 className={p.title}>
          確認待ち
          {count ? <span className={p.count}>{count}</span> : !asks.length && known ? <span className={p.none}>なし</span> : null}
        </h3>
        {hosts.map((host) => Object.keys(host.pc.state.failed).map((key) => (key.startsWith(askKey("")) ? <Failed key={`${host.sys.machine}/${key}`} pc={host.pc} name={key} /> : null)))}
        {asks.some(({ ask }) => !ask.answer && (ask.needs === "read" || ask.needs === "operate")) ? <p className={p.note}>{LASTING}</p> : null}
        {asks.map(({ host, ask }) => (
          <AskCard key={`${host.sys.machine}/${ask.id}`} host={host} ask={ask} held={held} onView={onView} />
        ))}
      </section>
    </div>
  );
}

/** 操作の失敗。したか分からないもの（黄色）と、していないもの（赤）を分ける */
export function Failed({ pc, name }: { pc: Pc; name: string }) {
  const x = pc.state.failed[name];
  if (!x) return null;
  return (
    <div className={p.failed} data-unsure={x.unsure || undefined} role="alert">
      <Icon name={x.unsure ? "question" : "warn"} className={p.mark} />
      <span>
        {x.text}
        {x.reason === "child_session_disabled" ? <span className={p.more}>docs/computer_use.md の「子セッションが無効なとき」に沿って設定してください。</span> : null}
      </span>
      <button type="button" className={p.close} aria-label="知らせを閉じる" onClick={() => pc.clear(name)}>
        <Icon name="close" />
      </button>
    </div>
  );
}

/** 回答のボタン。choices にあるものだけを出す。断るのは、並びが変わった直後でも押せる */
export function AskButtons({ host, ask, held, only, onDone }: { host: Host; ask: PcAsk; held: boolean; only?: readonly PcAnswer[]; onDone?: () => void }) {
  const { pc, sys } = host;
  const busy = pc.state.acting.includes(askKey(ask.id));
  const send = async (answer: PcAnswer) => {
    if (await pc.act(askKey(ask.id), "回答", (at) => answerPcAsk(at, ask, answer))) onDone?.();
  };
  return ask.choices
    .filter((x) => !only || only.includes(x))
    .map((x) => (
      <Button key={x} small={!!only} title={whyNot(sys)} disabled={busy || !canAct(sys) || (held && x !== "deny")} onClick={() => void send(x)}>
        {answerWord(x, ask)}
      </Button>
    ));
}

/** 確認待ちの 1 件。中身を読んで決めるもの（1 回だけの許可）は、ここでは許可できず、全文を出す画面へ進む */
function AskCard({ host, ask, held, onView }: { host: Host; ask: PcAsk; held: boolean; onView: OnView }) {
  const view = () => onView({ kind: "ask", machine: host.sys.machine, host: host.name, request: false, id: ask.id });
  const word = stateWord(host);
  const icon = ask.feature === "chrome" ? "globe" : "monitor";
  return (
    <article className={p.ask} data-final={ask.content?.final || undefined}>
      <div className={p.askHead} {...pressable(view)} aria-label={`${ask.target_name} の確認を開く`}>
        <Icon name={icon} className={s.agentIcon} />
        <div className={p.askText}>
          <bdi className={p.askName}>{ask.target_name}</bdi>
          <span className={p.sub}>{needsWord({ needs: ask.needs, action: ask.needs === "act" || ask.needs === "upload" ? (ask.content?.action ?? null) : null })}</span>
          <span className={p.sub}>
            {host.name}
            {word ? `（${word}）` : ""} · <bdi>{whoWord(ask)}</bdi>
          </span>
          {ask.answer ? <span className={p.sub}>許可済み（未使用）</span> : null}
          {ask.needs_grant ? <span className={p.warn}>Chrome での許可が必要です。</span> : null}
          {ask.feature === "computer_use" && (ask.needs === "read" || ask.needs === "operate") ? (
            <span className={p.sub}>
              {APP_PERMISSIONS}この PC が操作を受け付ける別のホストの会話も対象です。
            </span>
          ) : null}
          {denyNote(ask) ? <span className={p.sub}>{denyNote(ask)}</span> : null}
        </div>
      </div>
      <div className={p.acts}>
        <AskButtons host={host} ask={ask} held={held} only={["deny", "read", "operate"]} />
        {ask.choices.includes("once") || ask.needs === "stream" || ask.needs_grant ? (
          <Button small onClick={view}>
            {ask.choices.includes("once") ? "内容を確かめる" : "手順を見る"}
          </Button>
        ) : null}
      </div>
    </article>
  );
}

/** 状態を読めていないか、古いときの知らせ。cut は、切れたときの前回の内容に添える文 */
export function StateNotes({ host, cut }: { host: Host; cut: string }) {
  const { pc, sys } = host;
  const { status, old, error } = pc.state;
  return (
    <>
      {isCut(host) && status ? <p className={p.stale}>{cut}</p> : null}
      {isStale(host) ? (
        <p className={p.stale}>
          {status ? "更新できませんでした。前回の状態を表示しています" : "状態を取得できませんでした"}（{error?.message}）。
          <button type="button" className={s.link} onClick={pc.reload}>
            読み直す
          </button>
        </p>
      ) : null}
      {old ? <p className={p.stale}>鷺沢システムの更新が必要です。</p> : null}
      {status || old || isStale(host) ? null : <p className={p.note}>{isCut(host) ? "切断中のため確認できません。" : sys.state.status ? "読み込み中…" : "接続を確認しています…"}</p>}
    </>
  );
}

/** 一覧の Computer Use の見せ方。Child Session に対処が要るときは、悪いほうの色に合わせて、その様子も添える */
const appsLook = (x: PcComputerUse): Look => {
  const childSession = x.child_session;
  const look = computerUseLook(x);
  const { tone, word } = childSession ? CHILD_SESSION_LOOKS[childSession.state] : look;
  return childSession && (tone === "warn" || tone === "bad") ? { tone: look.tone === "bad" ? "bad" : tone, word: `${look.word}、Child Session: ${word}` } : look;
};

/** 1 つのホストの対象を 1 行ずつ。どれもアイコン・ランプ・名前・ホストの印と、右端の接続か停止のボタンだけで、ボタンのほかを押すと左に設定を開く。状態の文は読み上げと、なぞったときに出す。まだ何も読めていないホストは、理由を 1 行で出す */
function Entries({ host, held, opened, onSettings }: { host: Host; held: boolean } & ToSettings) {
  const { machine } = host.sys;
  const { status } = host.pc.state;
  const down = isCut(host);
  const tag = <HostTag name={host.name} down={down} />;
  if (!status)
    return (
      <li className={p.unknown}>
        {tag}
        <StateNotes host={host} cut="" />
      </li>
    );
  const { chrome, computer_use: apps } = status;
  const profiles = profilesOf(status);
  const at = pcSettingsOf(opened);
  const entry = (feature: PcFeature, look: Look, link: LinkOf | null, x?: (typeof profiles)[number]) => {
    const { icon } = FEATURES[feature];
    const name = x?.name ?? FEATURES[feature].name;
    const on = at?.machine === machine && at.feature === feature && (feature !== "chrome" || chromeOf(status, at.profile)?.id === x?.id);
    // 今の様子が分からない間は、前回の状態の色を出さない
    const tone = down ? "off" : isStale(host) ? "warn" : look.tone;
    const label = `${host.name} の ${name}（${stateWord(host) || look.word}）`;
    return (
      <li key={`${feature}/${x?.id ?? ""}`}>
        <div className={p.entry} data-on={on || undefined}>
          <button type="button" className={p.open} title={label} aria-label={label} aria-current={on || undefined} onClick={() => onSettings(pcSettingsId(machine, feature, x?.id ?? ""))}>
            <Icon name={icon} className={s.agentIcon} />
            <Lamp tone={tone} className={p.lamp} />
            <span>{name}</span>
            {tag}
          </button>
          {link ? <Link host={host} held={held} {...link} /> : null}
        </div>
        {link ? [link.name, stopOf(link.name)].map((key) => <Failed key={key} pc={host.pc} name={key} />) : null}
      </li>
    );
  };
  const chromeEntry = (x?: (typeof profiles)[number]) => {
    const id = x?.manageable ? x.id : null;
    return entry("chrome", chromeLook(x), id ? { name: `chrome:${id}`, off: x?.state === "off", send: (at, to) => linkChrome(at, id, to) } : null, x);
  };
  return (
    <>
      {!chrome.supported ? null : profiles.length ? profiles.map((x) => chromeEntry(x)) : chromeEntry()}
      {usesApps(apps) ? entry("apps", appsLook(apps), { name: "apps", off: apps.state === "off", send: linkComputerUse }) : null}
    </>
  );
}

/** そのホストへの操作のボタン。stop は連携の停止で、切れて見える間も押せる */
export function Act({ host, name, what, held = false, stop = false, small = false, children, send }: { host: Host; name: string; what: string; held?: boolean; stop?: boolean; small?: boolean; children: React.ReactNode; send: (instance: string) => Promise<PcStatus> }) {
  const { pc, sys } = host;
  return (
    <Button small={small} title={stop ? undefined : whyNot(sys)} disabled={pc.state.acting.includes(name) || held || (!stop && !canAct(sys))} onClick={() => void pc.act(name, what, send)}>
      {children}
    </Button>
  );
}

/** 1 つの対象の接続と停止。name は接続の操作の名前、off は停止中か */
type LinkOf = { name: string; off: boolean; send: (instance: string, to: PcLink) => Promise<PcStatus> };
/** 停止の操作の名前。接続と分けて、接続の応答を待つ間も押せるようにする */
const stopOf = (name: string): string => `${name}:stop`;

/** 接続か停止。今の状態でできるほうだけを出す。同じ場所で入れ替わるので、key を分けてフォーカスを残さない（続けて Enter を押しても接続しない） */
const Link = ({ host, held, name, off, send }: LinkOf & { host: Host; held: boolean }) =>
  off ? (
    <Act key="connect" small host={host} name={name} what="接続" held={held} send={(at) => send(at, "connect")}>
      接続
    </Act>
  ) : (
    <Act key="stop" small host={host} name={stopOf(name)} what="停止" stop send={(at) => send(at, "disconnect")}>
      停止
    </Act>
  );

/**
 * そのホストで配信中のタブと合成の、配信の名前。確かに分かるものだけを返す。
 * タブの番号は、配信の設定では会話ごと、/pc/status では Chrome のもので、照らし合わせられない。1 つの配信が使っているタブの数が、配信中のタブの全部の数（tabs）と同じときだけ、どのタブもその配信のものと分かる。
 * 合成は件数だけが届く。読めた配信の数と違えば、どれかの名前が分からないか時期がずれているので出さない
 */
const namesOf = (streams: readonly Stream[], host: string, tabs: number, mixes: number) => {
  const used = ({ windows }: Stream) => new Set(windows.flatMap(({ capture: x, status }) => (x.type === "chrome" && x.host === host && status === "running" ? [x.tab_id] : []))).size;
  const mixed = streams.filter((x) => x.compositor === host && x.reason !== "stopped_by_user");
  return { tab: streams.filter((x) => tabs > 0 && used(x) === tabs).map((x) => x.name), mix: mixed.length === mixes ? mixed.map((x) => x.name) : [] };
};

/** 履歴の状態の説明 */
const KEPT = { off: () => "残さない", waiting: () => "記録待ち（共有確認中・切断中）", recording: (x: number) => `記録中（直近 ${x} 秒）`, outdated: () => "合成ホストの更新が必要" } as const;

/** 配信中のタブと合成を、配信の名前ごとに分けたものと、履歴を答えた配信。複数の配信が使うものは、名前を並べた 1 つの組に入れて行を重ねない。名前が分からないもの（name は ""）は最後 */
function useStreams(hosts: readonly Host[], now: number) {
  const found = hosts.map((host) => {
    const { status } = host.pc.state;
    const tabs = profilesOf(status).flatMap(({ id, name, streams }) => (id ? streams.map((x) => ({ ...x, id, profile: name })) : []));
    return { host, tabs, mix: status?.computer_use.streams ?? { count: 0, seen_at: null } };
  });
  const any = found.some(({ tabs, mix }) => tabs.length || mix.count);
  // 配信を頼んだホストが名前を持つので、つながっている全部のホストに聞く。名前だけの変化は知らされないので、1 分ごとにも読み直す
  const live = any ? hosts.filter((x) => !isCut(x) && x.sys.state.status) : [];
  const { data } = useLoaded(`${live.map(({ sys, pc }) => `${sys.state.status?.instance}/${pc.state.status?.revision}`).join(" ")} ${now}`, async () => (await Promise.allSettled(live.map(({ sys }) => getStreams(sys.state.status?.instance ?? "")))).flatMap((x) => (x.status === "fulfilled" ? x.value : [])));
  const rows = found.flatMap(({ host, tabs, mix }) => {
    const names = namesOf(data ?? [], host.name, tabs.length, mix.count);
    return [
      ...tabs.map((x) => ({ host, key: `stream:${x.id}/${x.tab_id}`, count: 1, icon: "globe" as const, names: names.tab, title: x.title || "題名のないタブ", blackout: x.blackout ?? null, from: x.profile, seen: x.seen_at, send: (at: string) => stopTabStream(at, x.id, x.tab_id) })),
      ...(mix.count ? [{ host, key: "stream:apps", count: mix.count, icon: "monitor" as const, names: names.mix, title: `合成中 ${mix.count} 件`, blackout: undefined, from: "", seen: mix.seen_at, send: stopAppStreams }] : []),
    ];
  });
  const groups = Map.groupBy(rows, (x) => [...x.names].sort().join("、"));
  return {
    groups: [...groups].map(([name, rows]) => ({ name, rows })).sort((a, b) => Number(!a.name) - Number(!b.name)),
    kept: any ? (data ?? []).flatMap(({ name, compositor, history, history_seconds = 0 }) => (history ? [{ name, compositor, text: KEPT[history](history_seconds) }] : [])) : [],
  };
}

/** 配信中のタブとアプリ。タブを止めてもサイトの許可は残り、アプリは別のホストからの依頼分も含めて、その PC で合成中のものがすべて止まる */
function Streams({ hosts, groups, kept, held, now }: { hosts: readonly Host[] } & ReturnType<typeof useStreams> & { held: boolean; now: number }) {
  const failed = hosts.flatMap((host) => Object.keys(host.pc.state.failed).filter((key) => key.startsWith("stream:")).map((key) => <Failed key={`${host.sys.machine}/${key}`} pc={host.pc} name={key} />));
  if (!groups.length && !failed.length) return null;
  return (
    <section className={p.group} aria-label="配信中">
      <h3 className={p.title}>
        配信中<span className={p.total}>{groups.flatMap((x) => x.rows).reduce((n, x) => n + x.count, 0)}</span>
      </h3>
      {failed}
      {groups.map(({ name, rows }) => (
        <div key={name}>
          {name || groups.length > 1 ? <h4 className={p.stream}>{name || "名前不明"}</h4> : null}
          <ul className={p.list}>
            {rows.map((x) => (
              <li key={`${x.host.sys.machine}/${x.key}`} className={p.row} title={[x.title, x.from].filter(Boolean).join("\n")}>
                <Icon name={x.icon} className={s.agentIcon} />
                <bdi className={`${p.name} ${p.clip}`}>{x.title}</bdi>
                {x.blackout === undefined ? null : <span className={`${p.sub} ${x.blackout ? p.dark : ""}`}>{x.blackout ? BLACKOUT_WORDS[x.blackout] : LIVE_WORD}</span>}
                <HostTag name={x.host.name} down={isCut(x.host)} />
                <Seen at={x.seen} now={now} />
                <Act small host={x.host} name={x.key} what="配信を停止" held={held} send={x.send}>
                  停止
                </Act>
              </li>
            ))}
          </ul>
        </div>
      ))}
      {kept.length ? (
        <div>
          <h4 className={p.stream}>配信の履歴（映像と音声）</h4>
          <ul className={p.list}>
            {kept.map((x) => (
              <li key={`${x.compositor}/${x.name}`} className={p.row}>
                <bdi className={p.name}>{x.name}</bdi>
                <span className={p.sub}>{x.text}</span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </section>
  );
}

/** AI が最後に視聴を始めたか、映像や音声を取得した時刻。まだなら何も出さない */
function Seen({ at, now }: { at: string | null; now: number }) {
  const when = clockWhen(at, now);
  if (!at || !when) return null;
  const label = `AI が最後に視聴を始めたか、映像や音声を取得した時刻 ${when}`;
  return (
    <time className={`${p.sub} ${p.seen}`} dateTime={at} title={label} aria-label={label}>
      {when}
    </time>
  );
}
