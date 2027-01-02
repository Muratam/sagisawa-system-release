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
import { pcSettingsOf } from "../core/place.ts";
import { NEW, NOTICES, TURNS, isBoard } from "../core/session.ts";
import { Notices } from "./Banners.tsx";
import { DockSlot } from "./Dock.tsx";
import { focusIn, originOf, rootOf } from "./dom.ts";
import { isComposing } from "./ime.ts";
import { JobSlot, type JobSource } from "./Job.tsx";
import { NoticePane, TurnPane } from "./NoticePane.tsx";
import { MeContext, hostsOf, isCut, useHub, useMe, type Host, type Open, type System } from "./parts.tsx";
import type { OnView, PcView } from "./Pc.tsx";
import { PcDialog } from "./PcDialog.tsx";
import { PcSettings } from "./PcSettings.tsx";
import { knobPress, type SidePane } from "./side.ts";
import { Knobs, SIDE_ID, Side } from "./Side.tsx";
import { StartForm } from "./StartForm.tsx";
import { DownDock, Stopped, isDown } from "./Stopped.tsx";
import { Talk } from "./Talk.tsx";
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

/** ユーザーの名前と画像を、中の全部に渡す */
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
const PANES: readonly SidePane[] = ["ask", "work", "pc"];

/** 欄の中身。広い幅で選んだものは、次に開いたときも同じにする。settings は左に開いている PC 操作の設定（なければ null）で、URL から開いたときも一覧を並べる */
function usePane(wide: boolean, settings: string | null) {
  const [pane, setPane] = useState<SidePane>("work");
  useLayoutEffect(() => {
    try {
      const p = localStorage.getItem(PANE_KEY);
      // 今は無い中身（前の版の履歴とパートナー）は、どれもチャットの側に移った
      // eslint-disable-next-line react-hooks/set-state-in-effect -- 描く前に、保った中身にする
      setPane(PANES.find((x) => x === p) ?? (p ? "ask" : "work"));
    } catch {
      /* 読めなければ作業中 */
    }
  }, []);
  useLayoutEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- 保った中身より後に、設定に合わせる
    if (settings) setPane("pc");
  }, [settings]);
  return {
    pane,
    setPane: (x: SidePane) => {
      setPane(x);
      if (!wide) return;
      try {
        localStorage.setItem(PANE_KEY, x);
      } catch {
        /* 保てなくても切り替える */
      }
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
const knobOf = (call: Call | null): SidePane => (call && (isTalk(call) || isPartner(call)) ? "ask" : "work");

/** 会話（か新しい会話の画面）を指す組。id が "" なら、そのホストの表の統括 */
type Seat = { machine: string; id: string };

function Room({ hosts, on, nowhere, active }: { hosts: readonly Host[]; on: string; nowhere: string; active: boolean }) {
  const host = hosts.find((h) => h.sys.machine === on) ?? null;
  const sel = host?.sys ?? null;
  const { ref, wide } = useWide();
  const picked = sel?.state.picked ?? null;
  const { pane, setPane } = usePane(wide, pcSettingsOf(picked) ? picked : null);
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
  const listed = wide || open || isBoard(picked) || picked === NEW;
  useEffect(() => hub.setListed(listed), [listed]);

  const call = sel?.state.calls.find((c) => c.id === picked) ?? null;
  const mine: SidePane = picked === NEW ? "ask" : pcSettingsOf(picked) ? "pc" : knobOf(call);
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
  const move = (k: SidePane): boolean => {
    if (k !== "work") {
      const last = lastSeat.current;
      // 見ていない間に会話が新しくなったパートナーは、今の会話を開く
      const at = hosts.find((h) => h.sys.machine === last?.machine)?.sys.state;
      const old = at?.calls.find((c) => c.id === last?.id);
      const seat = last && { ...last, id: (old && partnerOf(old, at!.status)?.conversation_id) ?? last.id };
      return mine !== k && !(seat?.machine === on && seat.id === picked) && back(seat);
    }
    const to = host && !isCut(host) ? host.sys : hosts[0]?.sys;
    const front = to?.state.status?.supervisor.front_id;
    if (to && (!front || to !== sel || picked !== front)) go(to, "");
    return true;
  };
  const press = (k: SidePane) => {
    const next = knobPress(pane, k, { over: !wide, open: wide || open, on: mine === k });
    const moved = next.move !== "no" && move(k);
    setPane(k);
    if (!wide) setOpen(next.open || (next.move === "try" && !moved));
  };
  const alert = hosts.flatMap(({ sys, tag }) => alertsOf(sys.state).slice(0, 1).map((x) => (tag ? `${tag}: ${x.text}` : x.text)))[0] ?? "";
  const knobs = <Knobs pane={pane} narrow={!wide} open={wide || open} mine={mine} alert={alert} marks={marksOf(hosts.map((h) => h.sys), hosts.map((h) => h.pc))} onPress={press} />;
  const panel = <Side ref={side} hosts={hosts} sel={sel} pane={pane} active={active} narrow={!wide} open={wide || open} onOpen={go} onView={setView} />;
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
