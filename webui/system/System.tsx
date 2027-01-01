/**
 * 鷺沢システムの本体の画面。左に会話と入力欄、右にチャット・作業中・PC 操作の欄（Side.tsx）。狭い幅では欄を右端のつまみで、会話の表示の上に重ねて開く。
 * このホストと、直接つないだ別のホストを 1 つの画面にまとめる。取得と操作はホストごとに分かれていて（core/hub.ts と core/session.ts）、ここは並べるだけ。
 * 会話を開いているホスト（on）は 1 つで、左の会話と入力欄はそのホストの System だけを使う。番号はホストごとに重なるので、会話を指すときは、いつも System と番号の組で渡す。
 * 一度見せたら、見せていない間も隠すだけにして、読んでいた位置や開いた行を残す
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { Call } from "../core/api.ts";
import { hub } from "../core/hub.ts";
import { alertsOf, isPartner, isTalk, marksOf, partnerOf } from "../core/model.ts";
import { NEW, NOTICES, TURNS, isBoard, pcSettingsOf } from "../core/session.ts";
import { Notices } from "./Banners.tsx";
import { DockSlot } from "./Dock.tsx";
import { focusIn, originOf, rootOf } from "./dom.ts";
import { isComposing } from "./ime.ts";
import { JobSlot, type JobSource } from "./Job.tsx";
import { PAST_TABS, type PastTab } from "./Lists.tsx";
import { NoticePane, TurnPane } from "./NoticePane.tsx";
import { MeContext, hostsOf, isCut, useHub, useMe, type Host, type Open, type System } from "./parts.tsx";
import type { OnView, PcView } from "./Pc.tsx";
import { PcDialog } from "./PcDialog.tsx";
import { PcSettings } from "./PcSettings.tsx";
import { knobPress, type SideKnob, type SidePane } from "./side.ts";
import { Knobs, SIDE_ID, Side } from "./Side.tsx";
import { StartForm } from "./StartForm.tsx";
import { DownDock, Stopped, isDown } from "./Stopped.tsx";
import { Talk } from "./Talk.tsx";
import { inPast } from "./view.ts";
import s from "./system.module.css";

export function SystemScreen() {
  const view = useHub();
  const { active, on, list, failed } = view;
  const [opened, setOpened] = useState(active);
  if (active && !opened) setOpened(true);
  const hosts = hostsOf(view);
  // 見る役で断られたら（403）、ほかのホストの内容も一緒に隠す
  const own403 = !!hosts[0]?.sys.state.hidden;
  const nowhere = hosts.some((h) => h.tag === on) ? "" : list ? `この URL のホスト${on === "?" ? "" : `（${on}）`}は登録されていない。` : failed ? "ホストの一覧を読めない。つながると自動で開く。" : "接続を確認しています…";
  if (!opened || !hosts.length) return null;
  return (
    <div hidden={!active} className={s.root}>
      <Known own={hosts[0].sys}>
        <Room hosts={own403 ? hosts.slice(0, 1) : hosts} on={own403 ? "" : on} nowhere={own403 ? "" : nowhere} active={active} />
      </Known>
    </div>
  );
}

/** 本人の名前と画像を、中の全部に渡す */
const Known = ({ own, children }: { own: System; children: React.ReactNode }) => <MeContext value={useMe(own)}>{children}</MeContext>;

/** 右の欄を並べて置ける幅か（1000px から） */
function useWide() {
  const ref = useRef<HTMLDivElement>(null);
  const [wide, setWide] = useState(true);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    // 隠れている間（幅 0）は前のまま
    const measure = () => el.clientWidth && setWide(el.clientWidth >= 1000);
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return { ref, wide };
}

const PANE_KEY = "sagisawa-system-side";
const TAB_KEY = "sagisawa-system-side-tab";
const PANES: readonly SidePane[] = ["ask", "past", "work", "pc"];

/** 欄の中身と履歴のタブ。広い幅で選んだ中身は、次に開いたときも同じにする */
function useSideChoice() {
  const [pane, setPaneState] = useState<SidePane>("work");
  const [tab, setTabState] = useState<PastTab>("supervisor");
  useLayoutEffect(() => {
    try {
      // 前の「チャットの履歴」は、履歴の「チャット」に読み替える
      if (localStorage.getItem(PANE_KEY) === "ask-past") {
        localStorage.setItem(PANE_KEY, "past");
        localStorage.setItem(TAB_KEY, "chat");
      }
      // 前の「作業中の履歴」は、チャットの側に移った履歴に読み替える
      if (localStorage.getItem(PANE_KEY) === "work-past") localStorage.setItem(PANE_KEY, "past");
      // 前の「パートナー」は、一覧の移った「チャット」に読み替える
      if (localStorage.getItem(PANE_KEY) === "partner") localStorage.setItem(PANE_KEY, "ask");
      const [p, t] = [localStorage.getItem(PANE_KEY), localStorage.getItem(TAB_KEY)];
      /* eslint-disable react-hooks/set-state-in-effect -- 描く前に、保った中身にする */
      setPaneState(PANES.find((x) => x === p) ?? "work");
      setTabState(PAST_TABS.find((x) => x.id === t)?.id ?? "supervisor");
      /* eslint-enable react-hooks/set-state-in-effect */
    } catch {
      /* 読めなければ作業中 */
    }
  }, []);
  const keep = (key: string, v: string) => {
    try {
      localStorage.setItem(key, v);
    } catch {
      /* 保てなくても切り替える */
    }
  };
  return {
    pane,
    tab,
    setPane: (x: SidePane, save: boolean) => {
      setPaneState(x);
      if (save) keep(PANE_KEY, x);
    },
    setTab: (x: PastTab) => {
      setTabState(x);
      keep(TAB_KEY, x);
    },
  };
}

/** 重ねた欄を、外を押すか Esc で閉じる。面や拡大した画像が開いている間は、先にそちらが閉じる */
function useDismiss(on: boolean, id: string, side: React.RefObject<HTMLElement | null>, close: () => void) {
  const run = useRef(close);
  useEffect(() => {
    run.current = close;
  });
  useEffect(() => {
    if (!on) return;
    const root = side.current && rootOf(side.current);
    if (!root) return;
    const knobs = () => [...root.querySelectorAll<HTMLElement>(`[aria-controls="${id}"]`)];
    const busy = () => !!root.querySelector(":popover-open, dialog:modal");
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented || isComposing(e) || busy()) return;
      e.preventDefault();
      const inside = side.current?.contains(focusIn(side.current));
      const back = knobs().find((k) => k.getAttribute("aria-expanded") === "true");
      run.current();
      if (inside) back?.focus({ preventScroll: true });
    };
    const onDown = (e: PointerEvent) => {
      const at = originOf(e);
      if (busy() || side.current?.contains(at) || knobs().some((k) => k.contains(at))) return;
      run.current();
    };
    document.addEventListener("keydown", onKey);
    document.addEventListener("pointerdown", onDown);
    return () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("pointerdown", onDown);
    };
  }, [on, id, side]);
}

/** 会話を開いているときに選択中になるつまみ */
const knobOf = (call: Call | null): SideKnob => (call && (isTalk(call) || isPartner(call)) ? "ask" : "work");

/** 会話（か新しい会話の画面）を指す組。id が "" なら、そのホストの表の統括 */
type Seat = { machine: string; id: string };

function Room({ hosts, on, nowhere, active }: { hosts: readonly Host[]; on: string; nowhere: string; active: boolean }) {
  const host = hosts.find((h) => h.sys.machine === on) ?? null;
  const sel = host?.sys ?? null;
  const { ref, wide } = useWide();
  const { pane, tab, setPane, setTab } = useSideChoice();
  const [open, setOpen] = useState(false);
  const [slot, setSlot] = useState<HTMLElement | null>(null);
  const side = useRef<HTMLElement>(null);
  // PC 操作のダイアログ。欄を閉じていても、「確認が要るもの」から開ける
  const [view, setView] = useState<PcView | null>(null);
  // チャットのつまみで戻る会話（チャットかパートナー）
  const lastSeat = useRef<Seat | null>(null);
  // 「会話に戻る」で戻る会話（表として開いていたら id が "" で、戻るときの表を開く）
  const lastTalk = useRef<Seat | null>(null);
  const close = useCallback(() => setOpen(false), [setOpen]);
  useDismiss(!wide && open, SIDE_ID, side, close);
  const picked = sel?.state.picked ?? null;
  const listed = wide || open || isBoard(picked) || picked === NEW;
  useEffect(() => hub.setListed(listed), [listed]);

  const call = sel?.state.calls.find((c) => c.id === picked) ?? null;
  // 履歴から開いた会話は、統括やワーカーでも、欄が履歴の間はチャットの側とみなす（狭い幅で、つまみを 1 回押すと元の履歴に戻れる）
  const fromPast = pane === "past" && !!call && inPast(call);
  const own: SideKnob = picked === NEW ? "ask" : pcSettingsOf(picked) ? "pc" : knobOf(call);
  const mine = fromPast ? "ask" : own;
  const onLead = !!sel?.state.onLead;
  useEffect(() => {
    if (call || picked === NEW) lastTalk.current = { machine: on, id: onLead ? "" : (call?.id ?? NEW) };
    if (call && knobOf(call) === "ask") lastSeat.current = { machine: on, id: call.id };
  }, [call, picked, on, onLead]);
  /** 会話を開く。先にそのホストで開くものを決め、画面をそのホストへ移す（知らせは 1 回で済む） */
  const go = useCallback<Open>(
    (sys, id) => {
      if (id) sys.pick(id);
      else sys.home();
      hub.turn(sys.machine);
      setOpen(false);
    },
    [setOpen],
  );
  const onSpot = useCallback(
    (sys: System, conversation: string, message: number) => {
      sys.openMessage({ conversation, message });
      hub.turn(sys.machine);
    },
    [],
  );
  /** 覚えていた会話へ戻る。無くなっていれば偽 */
  const back = (seat: Seat | null): boolean => {
    const sys = hosts.find((h) => h.sys.machine === seat?.machine)?.sys;
    if (!sys || !seat || (seat.id && seat.id !== NEW && !sys.state.calls.some((c) => c.id === seat.id))) return false;
    go(sys, seat.id);
    return true;
  };
  /** 左の会話をそのつまみのものにする（作業中は開いているホストの表の統括で、切れていればこのホストのもの。チャットは前に開いたチャットかパートナー）。移せないか、もう開いていれば偽 */
  const move = (k: SideKnob): boolean => {
    if (k !== "work") {
      const last = lastSeat.current;
      // 見ていない間に会話が新しくなったパートナーは、今の会話を開く
      const at = hosts.find((h) => h.sys.machine === last?.machine)?.sys.state;
      const old = at?.calls.find((c) => c.id === last?.id);
      const seat = last && { ...last, id: (old && partnerOf(old, at!.status)?.conversation_id) ?? last.id };
      return own !== k && !(seat?.machine === on && seat.id === picked) && back(seat);
    }
    const to = host && !isCut(host) ? host.sys : hosts[0]?.sys;
    const front = to?.state.status?.supervisor.front_id;
    if (to && (!front || to !== sel || picked !== front)) go(to, "");
    return true;
  };
  const press = (k: SideKnob) => {
    const next = knobPress(pane, k, { over: !wide, open: wide || open, on: mine === k });
    const moved = next.move !== "no" && move(k);
    setPane(next.pane, wide);
    if (!wide) setOpen(next.open || (next.move === "try" && !moved));
  };
  const alert = hosts.flatMap(({ sys, tag }) => alertsOf(sys.state).slice(0, 1).map((x) => (tag ? `${tag}: ${x.text}` : x.text)))[0] ?? "";
  const knobs = <Knobs pane={pane} narrow={!wide} open={wide || open} mine={mine} alert={alert} marks={marksOf(hosts.map((h) => h.sys), hosts.map((h) => h.pc))} onPress={press} />;
  const panel = <Side ref={side} hosts={hosts} sel={sel} pane={pane} tab={tab} onTab={setTab} active={active} narrow={!wide} open={wide || open} onOpen={go} onView={setView} />;
  return (
    <DockSlot.Provider value={slot}>
      <div ref={ref} className={s.body}>
        <div className={s.main}>
          <div className={s.viewArea} data-narrow={!wide || undefined}>
            {sel ? (
              <Main key={on} sys={sel} hosts={hosts} active={active} onOpen={go} onSpot={onSpot} onView={setView} onBack={() => back(lastTalk.current) || go(sel, "")} />
            ) : nowhere ? (
              <div className={s.blank}>
                <p>{nowhere}</p>
                {hosts[0] ? (
                  <button type="button" onClick={() => go(hosts[0].sys, "")}>
                    {hosts[0].name}を開く
                  </button>
                ) : null}
              </div>
            ) : null}
            {wide ? null : (
              <div className={s.drawer} data-open={open}>
                {knobs}
                {panel}
              </div>
            )}
          </div>
          <div ref={setSlot} className={s.dockSlot} />
          {/* 別の会話へ移った後に届いた失敗も、どのホストのものかを付けて出す */}
          {hosts.map(({ sys, name, tag }) =>
            sys.toast ? (
              <p key={`${sys.machine}/${sys.toast.n}`} className={s.toast} role="status">
                {tag || sys !== sel ? `${name}: ` : ""}
                {sys.toast.text}
              </p>
            ) : null,
          )}
        </div>
        {wide ? (
          <>
            <div className={s.rail}>{knobs}</div>
            {panel}
          </>
        ) : null}
        {view ? <PcDialog view={view} hosts={hosts} onClose={() => setView(null)} /> : null}
      </div>
    </DockSlot.Provider>
  );
}

/** 左の会話。sys は会話を開いているホストで、替わったら作り直す */
function Main({ sys, hosts, active, onOpen, onSpot, onView, onBack }: { sys: System; hosts: readonly Host[]; active: boolean; onOpen: Open; onSpot: (sys: System, conversation: string, message: number) => void; onView: OnView; onBack: () => void }) {
  const { state, wantJobs, readOutput, readSize } = sys;
  const { calls, picked, jobs, details, tries } = state;
  const down = !!state.error;
  const now = useRef(sys);
  useLayoutEffect(() => {
    now.current = sys;
  });
  // 描くたびに作り直さない。開くのは、いつもこのホストの会話
  const choose = useCallback((id: string) => onOpen(now.current, id), [onOpen]);
  const source = useMemo<JobSource>(() => ({ jobs, details, tries, calls, down, wantJobs, readOutput, readSize, onPick: choose }), [jobs, details, tries, calls, down, wantJobs, readOutput, readSize, choose]);
  const call = calls.find((c) => c.id === picked) ?? null;
  const settings = pcSettingsOf(picked);
  return (
    <JobSlot.Provider value={source}>
      <Notices sys={sys} onPick={choose} />
      {state.hidden || call || !picked || picked === NEW || settings ? null : (
        <div className={s.backBar}>
          <button type="button" className={s.link} onClick={onBack}>
            会話に戻る
          </button>
        </div>
      )}
      {state.hidden ? (
        <Blank sys={sys} active={active} />
      ) : picked === NEW ? (
        <StartForm sys={sys} hosts={hosts} active={active} onOpen={onOpen} />
      ) : picked === TURNS ? (
        <TurnPane hosts={hosts} onOpen={onOpen} onView={onView} />
      ) : picked === NOTICES ? (
        <NoticePane hosts={hosts} onOpen={onOpen} onSpot={onSpot} />
      ) : settings ? (
        <PcSettings key={picked} hosts={hosts} {...settings} onView={onView} />
      ) : call ? (
        // 表が替わっても入力欄を作り直さず、フォーカス・変換・音声入力を続ける
        <Talk key={state.onLead ? "front" : call.id} sys={sys} call={call} active={active} onPick={choose} />
      ) : (
        <Blank sys={sys} active={active} />
      )}
    </JobSlot.Provider>
  );
}

/** 何も開いていないとき */
function Blank({ sys, active }: { sys: System; active: boolean }) {
  const { status, error, gone, hidden } = sys.state;
  if (hidden || !status) return <div className={s.blank}>{error ? null : <p>接続を確認しています…</p>}</div>;
  if (gone)
    return (
      <div className={s.blank}>
        <p>この URL の {gone} は開けない。無くなったか、同じ番号の別のものに変わった可能性がある。</p>
        <button type="button" onClick={sys.home}>
          今の統括を開く
        </button>
      </div>
    );
  return (
    <>
      {isDown(sys, null) ? <Stopped sys={sys} call={null} /> : null}
      <div className={s.scroller}>
        <p className={s.empty}>記録はまだ無い</p>
      </div>
      {isDown(sys, null) ? <DownDock sys={sys} active={active} /> : null}
    </>
  );
}
