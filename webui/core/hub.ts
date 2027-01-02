/**
 * 鷺沢システムの本体の画面（<sagisawa-system>）の、ページに 1 つの状態。要素を置き直しても、書きかけと読んだ内容が残る。
 * - ホストごとに Session を 1 つ持ち、画面に出している分だけを読む。会話を開いているホスト（on）は 1 つで、それ以外は一覧か見張りだけ
 * - 場所（どのホストのどの会話か）は、外から open で受け取り、替わったら onNavigate で返す。アドレスバーには触れない
 */
import { createHosts, type Hosts } from "./hosts.ts";
import { feedOf } from "./feed.ts";
import { alertMark, hasNewAlert, marksOf, samePlace, type Mark } from "./model.ts";
import type { ConversationTarget, Place } from "./place.ts";
import { createPc, type Pc, type PcStore } from "./pc.ts";
import { createSession, type Level, type Session, type System } from "./session.ts";

/** active は画面を見せているか、on は会話を開いているホスト（このホストなら ""）、systems と pcs は一覧にあるホスト（"" はこのホスト）の、会話と PC 操作の状態 */
export type HubView = Hosts & { active: boolean; on: string; systems: Readonly<Record<string, System>>; pcs: Readonly<Record<string, Pc>> };
/** replace は、開いていた会話が無くなって移ったか。履歴に積まず、今の場所を置き換える */
export type Navigation = { target: ConversationTarget; replace: boolean };

const TITLE = "● ";
/** ブラウザのタブの題名に「● 」を付ける・外す */
const markTitle = (on: boolean) => {
  const { title } = document;
  if (title.startsWith(TITLE) !== on) document.title = on ? TITLE + title : title.slice(TITLE.length);
};
const seen = () => !document.hidden && document.hasFocus();

function createHub() {
  const sessions = new Map<string, Session>();
  const pcs = new Map<string, PcStore>();
  // ホストごとの、題名の印のために前に見た値
  const marks = new Map<string, string>();
  // ホストごとの、開いている場所（無いか null なら表の統括）と、外に知らせた今の場所
  const places = new Map<string, Place | null>();
  let on = "";
  let told: ConversationTarget = { host: "", conversation: null };
  // 要素を置いて見せている（shown）・置いて隠している（hidden）・置いていない（null。何も読まない）
  let mode: "shown" | "hidden" | null = null;
  let listed = false;
  let mark: Mark = null;
  const listeners = new Set<() => void>();
  const navigates = new Set<(x: Navigation) => void>();

  const hosts = createHosts(() => arrange());
  const shot = (): HubView => ({ ...hosts.view(), active: mode === "shown", on, systems: Object.fromEntries([...sessions].map(([machine, x]) => [machine, x.view()])), pcs: Object.fromEntries([...pcs].map(([machine, x]) => [machine, x.view()])) });
  let view = shot();
  const publish = () => {
    view = shot();
    mark = marksOf(Object.values(view.systems), Object.values(view.pcs)).tab;
    for (const run of [...listeners]) run();
  };

  /** 見ていない間に新しい異常かユーザーの対応待ちが出たら、題名に印を付ける。内容は出さない */
  const watchAlerts = (machine: string, session: Session) => {
    const now = alertMark(session.view().state);
    if (now === null) return;
    if (hasNewAlert(marks.get(machine) ?? null, now) && !seen()) markTitle(true);
    marks.set(machine, now);
  };
  const clearTitle = () => {
    if (seen()) markTitle(false);
  };

  const tell = (replace = false) => {
    const target = { host: on, conversation: places.get(on) ?? null };
    if (told.host === on && samePlace(told.conversation, target.conversation)) return;
    told = target;
    for (const run of [...navigates]) run({ target, replace });
  };

  const levelOf = (machine: string): Level | null => (!mode ? null : mode === "hidden" ? "watch" : machine === on ? "open" : listed ? "list" : "watch");
  /** 一覧のホストの分だけ Session を持ち、見せているものに合わせて読む深さを替える */
  function arrange(): void {
    const names = new Set(["", ...(hosts.view().list ?? []).map((x) => x.name)]);
    for (const [machine, session] of sessions)
      if (!names.has(machine)) {
        session.dispose();
        sessions.delete(machine);
        pcs.delete(machine);
        marks.delete(machine);
      }
    for (const machine of names) {
      if (sessions.has(machine)) continue;
      const session = createSession(feedOf(machine), {
        onAt: (at, replace) => {
          places.set(machine, at);
          if (machine === on) tell(replace);
        },
      });
      sessions.set(machine, session);
      const pc = createPc(
        () => publish(),
        () => void session.view().sync(),
      );
      pcs.set(machine, pc);
      session.subscribe(() => {
        watchAlerts(machine, session);
        pc.see(session.view().state);
        publish();
      });
      session.view().goTo(places.get(machine) ?? null);
    }
    for (const [machine, session] of sessions) session.setLevel(levelOf(machine));
    publish();
  }
  const setOn = (machine: string) => {
    on = machine;
    arrange();
  };

  return {
    view: () => view,
    subscribe: (run: () => void): (() => void) => {
      listeners.add(run);
      return () => void listeners.delete(run);
    },
    setMode: (next: typeof mode) => {
      if (next === mode) return;
      const listen = next ? "addEventListener" : "removeEventListener";
      window[listen]("focus", clearTitle);
      document[listen]("visibilitychange", clearTitle);
      mode = next;
      hosts.setMode(mode);
      arrange();
    },
    /** 会話を開いていないホストの一覧を、画面に出しているか */
    setListed: (now: boolean) => {
      if (now === listed) return;
      listed = now;
      arrange();
    },
    /** 画面の中で、会話を開くホストを替える。先にそのホストで開くものを決めてから呼ぶ */
    turn: (machine: string) => {
      setOn(machine);
      tell();
    },
    /** 外から渡された場所を開く。onNavigate では知らせない */
    open: ({ host, conversation }: ConversationTarget) => {
      told = { host, conversation };
      places.set(host, conversation);
      setOn(host);
      sessions.get(host)?.view().goTo(conversation);
    },
    refresh: () => {
      for (const session of sessions.values()) void session.view().sync();
    },
    onNavigate: (run: (x: Navigation) => void): (() => void) => {
      navigates.add(run);
      return () => void navigates.delete(run);
    },
    /** 異常（bad）かユーザーの対応待ち（ask）があるか */
    mark: () => mark,
  };
}

/** 1 ページに 1 つ */
export const hub = createHub();
