/** 鷺沢システムの画面の小さな部品: AI のアイコンとランプ・一覧の行・選択肢・操作できるかの判定 */
import { createContext, useEffect, useMemo, useState, useSyncExternalStore } from "react";
import type { Call, Partner, Peer } from "../core/api.ts";
import { cutWord } from "../core/hosts.ts";
import { hub, type HubView } from "../core/hub.ts";
import { callName, canOperate, knownAlerts, placeOf, type Lamp } from "../core/model.ts";
import type { Pc } from "../core/pc.ts";
import { queryOfTarget } from "../core/place.ts";
import type { System } from "../core/session.ts";
import { AgentFace, HostTag, Photo } from "../shared/components/Identity.tsx";
import type { Tone } from "../shared/components/Status.tsx";
import { Icon } from "../shared/icons/Icon.tsx";
import type { JobSource } from "./Job.tsx";
import s from "./system.module.css";

export type { System };
/** 画面に出す 1 つのホスト。pc はその PC 操作、name は画面に出す名前、peer は接続の様子（このホストなら null）、tag は行に付ける印（このホストなら ""） */
export type Host = { sys: System; pc: Pc; name: string; peer: Peer | null; tag: string };
/** 会話を開く。id が "" なら、そのホストの表の統括 */
export type Open = (sys: System, id: string) => void;

/** ページに 1 つの状態 */
export const useHub = (): HubView => useSyncExternalStore(hub.subscribe, hub.view);
/** 画面に出すホストの全部（先頭がこのホスト） */
export const hostsOf = ({ own, list, systems, pcs }: HubView): Host[] =>
  ["", ...(list ?? []).map((x) => x.name)].flatMap((tag) => (systems[tag] ? [{ sys: systems[tag], pc: pcs[tag], name: tag || own, peer: list?.find((x) => x.name === tag) ?? null, tag }] : []));

/** 前回の内容を出しているだけか（一覧で切断と分かったか、最後の読み込みに失敗した） */
export const isCut = ({ sys, peer }: Pick<Host, "sys" | "peer">): boolean => !!sys.state.error || (!!peer && !peer.connected);
/** ホストの見出しに出す様子 */
export function hostLook(h: Pick<Host, "sys" | "peer">): { down: boolean; alert: boolean; tone: Tone; word: string; why: string } {
  const { error, status } = h.sys.state;
  const down = isCut(h);
  const alert = !down && !!knownAlerts(h.sys.state)?.length;
  return { down, alert, tone: down ? "off" : alert ? "bad" : "ok", word: down ? cutWord(h.peer) || "再取得に失敗中" : status?.restarting ? "再起動待ち" : "", why: down ? (h.peer?.failure ?? error?.message ?? "") : "" };
}

export const canAct = (sys: System): boolean => canOperate(sys.state);
/** 今は操作できない理由（できるなら undefined）。押せないボタンの title にも使う */
export const whyNot = (sys: System): string | undefined => (canAct(sys) ? undefined : sys.state.error ? sys.state.error.relogin ? "ログインが切れているので、今は操作できない" : "接続が切れているので、今は操作できない" : sys.state.status ? "再起動を待っているので、今は操作できない" : "接続を確認している");

export const Face = AgentFace;

/** 読んだアイコン（data URL）。版と組で覚える */
const icons = new Map<string, Promise<string>>();
/** すぐに描けるようにしてから渡し、差し替えでちらつかせない。壊れた画像なら失敗する */
async function drawable({ type, data }: { type: string; data: string }): Promise<string> {
  const image = new Image();
  image.src = `data:${type};base64,${data}`;
  await image.decode();
  return image.src;
}
/** アイコンの URL。owner は持ち主の経路、version は画像の版。画像が無い・まだ読めていないなら "" */
function useImage({ machine, readIcon }: System, owner: string, version: string | null | undefined): string {
  const [got, setGot] = useState({ key: "", url: "" });
  const key = version ? `${machine}/${owner}/${version}` : "";
  useEffect(() => {
    if (!key) return;
    let stop = false;
    const url = icons.get(key) ?? readIcon(owner).then(drawable);
    icons.set(key, url);
    url.then((x) => stop || setGot({ key, url: x }), () => icons.delete(key));
    return () => {
      stop = true;
    };
  }, [key, owner, readIcon]);
  return got.key === key ? got.url : "";
}
export const useIcon = (sys: System, partner: Partner | undefined): string => useImage(sys, partner ? `partners/${encodeURIComponent(partner.id)}` : "", partner?.icon);

/** 画面に出すユーザーの名前と画像（"" なら本の絵）。表示だけに使い、送る文や発言者の判定には使わない */
export type Me = { name: string; icon: string };
export const MeContext = createContext<Me>({ name: "ユーザー", icon: "" });
/** own はこのホスト。別のホストの会話でも、見ているユーザーは同じなのでこれを使う */
export function useMe(own: System): Me {
  const user = own.state.status?.user;
  const icon = useImage(own, "user", user?.icon);
  const name = user?.login ?? "ユーザー";
  return useMemo(() => ({ name, icon }), [name, icon]);
}
/** 「<名前>待ち」など。狭ければ名前の方を省略する */
export const Named = ({ name, tail }: { name: string; tail: string }) => (
  <span className={s.named}>
    <span>{name}</span>
    {tail}
  </span>
);

/** パートナーの顔。画像が無ければ人の印 */
export const PartnerFace = ({ icon, className }: { icon: string; className: string }) =>
  icon ? (
    <Photo src={icon} className={className} />
  ) : (
    <span className={`${className} ${s.faceMark}`} aria-hidden>
      <Icon name="person" className={s.partnerMark} />
    </span>
  );

/** 文の中の、会話へ移るボタン（コマンドの起動元）。一覧に無い会話なら id だけを出す */
export function CallLink({ id, calls, onPick }: { id: string; calls: readonly Call[]; onPick: (id: string) => void }) {
  const call = calls.find((c) => c.id === id);
  if (!call) return <>{id}</>;
  return (
    <button type="button" className={s.link} onClick={() => onPick(id)}>
      {callName(call)}
    </button>
  );
}

/** コマンドの行（Job.tsx）に渡す、そのホストの値と読み方 */
export function jobSource({ state, wantJobs, readOutput, readSize }: System, onPick: (id: string) => void): JobSource {
  const { jobs, details, tries, calls, error } = state;
  return { jobs, details, tries, calls, down: !!error, wantJobs, readOutput, readSize, onPick };
}

/** 会話を新しいタブで開く URL。今のページに、場所のクエリを付ける。id が空なら、いつもの会話（表の統括） */
export const urlOf = (sys: System, id: string): string => location.pathname + queryOfTarget({ host: sys.machine, conversation: id ? placeOf(id, sys.state.calls) : null });

/** 右下に重ねるランプ。hold は点いたまま、run は明滅 */
export const LampDot = ({ lamp, className }: { lamp: Lamp; className: string }) => (lamp ? <i className={className} data-lamp={lamp} aria-hidden /> : null);

/** 行そのものを押せるようにする。行の中のボタンを押したときは何もしない */
export function pressable(run: () => void) {
  const inner = (e: React.SyntheticEvent) => e.target !== e.currentTarget && (e.target as Element).closest("button") !== null;
  return {
    role: "button",
    tabIndex: 0,
    onClick: (e: React.MouseEvent) => {
      if (!inner(e)) run();
    },
    onKeyDown: (e: React.KeyboardEvent) => {
      if ((e.key !== "Enter" && e.key !== " ") || inner(e)) return;
      e.preventDefault();
      run();
    },
  };
}

/** 横に並んだ選択肢 */
export function Seg({ label, items, pick, disabled = false, onPick }: { label: string; items: readonly { id: string; name: string }[]; pick: string; disabled?: boolean; onPick: (id: string) => void }) {
  return (
    <div className={s.seg} role="group" aria-label={label}>
      {items.map((x) => (
        <button key={x.id} type="button" title={x.id === x.name ? undefined : x.id} aria-pressed={x.id === pick} disabled={disabled} onClick={() => onPick(x.id)}>
          {x.name}
        </button>
      ))}
    </div>
  );
}

/** 一覧の 1 行（会話・タスク）: アイコンとランプ・番号・題・右端の様子と時刻。label は読み上げとなぞったときの文（全部）、href があれば新しいタブでも開ける、dim は題が無いことを示す薄い字、note は題の下の 2 段目（詳細の画面の一覧だけ）、text はその下に省略せずに出す文、host は所属先のホスト（印の要らないものは無し） */
export function Line({ face, lamp = null, id, name = "", host, word = "", when = "", note = "", text = "", dim = false, current = false, label, href, onClick }: { face: React.ReactNode; lamp?: Lamp; id: string; name?: string; host?: Host; word?: string; when?: string; note?: string; text?: string; dim?: boolean; current?: boolean; label: string; href?: string; onClick: () => void }) {
  const body = (
    <>
      <span className={s.rowFace}>
        {face}
        <LampDot lamp={lamp} className={s.rowLamp} />
      </span>
      <b className={s.rowId}>{id}</b>
      <span className={s.rowTitle} data-dim={dim || undefined}>
        {name}
        {note ? <span className={s.rowNote}>{note}</span> : null}
        {text ? <span className={s.rowText}>{text}</span> : null}
      </span>
      {host ? <HostTag name={host.tag} down={isCut(host)} /> : null}
      {word ? <span className={s.rowWhen}>{word}</span> : null}
      {when ? <span className={s.rowWhen}>{when}</span> : null}
    </>
  );
  const whole = host?.tag ? `${host.tag} の ${label}` : label;
  const common = { className: s.row, "aria-current": current ? ("page" as const) : undefined, "aria-label": whole, title: whole };
  if (!href)
    return (
      <button type="button" {...common} onClick={onClick}>
        {body}
      </button>
    );
  return (
    <a
      {...common}
      href={href}
      onClick={(e) => {
        // 修飾キー付きは新しいタブ
        if (e.ctrlKey || e.metaKey || e.shiftKey || e.button !== 0) return;
        e.preventDefault();
        onClick();
      }}
    >
      {body}
    </a>
  );
}
