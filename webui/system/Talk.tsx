import { memo, useCallback, useLayoutEffect, useMemo, useState } from "react";
import { BgElapsed } from "./Fold.tsx";
import { Composer } from "./Composer.tsx";
import { copyText } from "../shared/components/Code.tsx";
import { Figures } from "./Mermaid.tsx";
import { useMic } from "./useMic.ts";
import { usePasteDrop } from "./usePasteDrop.ts";
import type { Call, FileInfo, Message, Progress } from "../core/api.ts";
import { Answer, ME, Self, Turn, UserBubble, type Who } from "./Bubbles.tsx";
import { DetailSlot, type DetailSource } from "./Detail.tsx";
import { Dock } from "./Dock.tsx";
import { Card, Others, Pictures } from "./Files.tsx";
import { arrived, asksUser, callKey, callName, failWord, filesOf, isPartner, isRousing, isTalk, isWorker, looseFiles, noticeFailed, noticePlain, noticeTitle, partnerOf, readOnlyReason, replyAsksUser, replyTo, replying, roleName, sendWay, steered, type Jobs, type Sending } from "../core/model.ts";
import { Notice } from "./Notice.tsx";
import { useIcon, whyNot, type System } from "./parts.tsx";
import { Added, Prompt } from "./Prompt.tsx";
import { Steps } from "./Steps.tsx";
import { DownDock, Stopped, Unlinked, isDown } from "./Stopped.tsx";
import { NOTICES } from "../core/session.ts";
import { useBottom, useEnter } from "./useBottom.ts";
import s from "./system.module.css";

/** 「入力欄に戻す」を押しても入力欄のフォーカスを外さない。狭い幅では、外れると入力欄が縮んでボタンの位置がずれ、押したことにならない */
const keepFocus = (e: React.MouseEvent) => e.preventDefault();

/** 開いた会話。上の行は無く、下は入力欄だけ（読むだけの会話には無い） */
export function Talk({ sys, call, active, onPick }: { sys: System; call: Call; active: boolean; onPick: (id: string) => void }) {
  return (
    <>
      <Log sys={sys} call={call} onPick={onPick} />
      {!call.running && isDown(sys, call) ? <DownDock sys={sys} id={call.id} active={active} /> : null}
      {!call.running || isWorker(call) ? null : (
        <Dock inside={isTalk(call)}>
          <Reply sys={sys} call={call} active={active} />
        </Dock>
      )}
    </>
  );
}

/** パートナーの今の会話がつながらなければ、そのパートナー */
const lostOf = (call: Call, state: System["state"]) => {
  const partner = partnerOf(call, state.status);
  return partner?.failure && partner.conversation_id === call.id ? partner : null;
};

/** 会話が止まっている・つながらないときの帯（使えるなら何も出さない） */
function Halted({ sys, call }: { sys: System; call: Call }) {
  const lost = lostOf(call, sys.state);
  if (lost) return <Unlinked sys={sys} p={lost} />;
  return call.running || isWorker(call) ? null : <Stopped sys={sys} call={call} />;
}

/** 会話の表示: 止まっているときの帯と、発言・経過・返答 */
function Log({ sys, call, onPick }: { sys: System; call: Call; onPick: (id: string) => void }) {
  const { state, openSteps, reuse, restore } = sys;
  const { id } = call;
  const { messages, progress, files, calls } = state;
  const ready = !!messages;
  const { box, log, showTop, stay, hold } = useBottom(callKey(call), ready);
  useEnter(log, ready);
  // 「システムの異常・未処理」から開いたら、その発言の頭を見せる
  const spot = state.spot?.conversation === id ? state.spot : null;
  useLayoutEffect(() => {
    if (!spot || !ready) return;
    const row = log.current?.querySelector<HTMLElement>(`[data-message="${spot.message}"]`);
    if (!row) return;
    const fold = row.querySelector<HTMLDetailsElement>(":scope > [data-notice] > details");
    if (fold) fold.open = true;
    showTop(row);
    row.focus({ preventScroll: true });
  }, [spot, ready, log, showTop]);
  const { readDetail, readBlob, readHidden } = sys;
  const detail = useMemo<DetailSource>(() => ({ id, readDetail, readBlob, readHidden }), [id, readDetail, readBlob, readHidden]);
  const readOnly = !!readOnlyReason(call);
  const partner = partnerOf(call, state.status);
  const icon = useIcon(sys, partner);
  const name = partner?.name;
  const self = useMemo(() => (name ? { name, icon } : null), [name, icon]);
  const sent = state.sending[id];
  const here = !!sent && (sent.steer === undefined ? !!messages && !!sent.base && arrived(messages, sent, files) : steered(progress, sent));
  const mine = sent && !here ? sent : null;
  const wait = messages?.filter((m) => m.status === "pending") ?? [];
  const attached = sys.attached.filter((x) => x.to === id);
  const loose = looseFiles(files);
  // ワーカーへの依頼は統括から届く。送り元の記録が無ければ、ワーカーの会話では担当の統括とみなす
  const lead = call.task?.supervisor_id;
  const from = (m: Message): Call | Who | "supervisor" | null => {
    const c = calls.find((x) => x.id === m.sender_id);
    // 一覧に無い会話から届いた文を、ユーザーの発言にしない
    if (m.sender_id && !c) return { name: m.sender_id, provider: null };
    return c ?? (isWorker(call) && m.source === "user" ? (calls.find((x) => x.id === lead) ?? "supervisor") : null);
  };
  return (
    <>
      {spot ? (
        <div className={s.backBar}>
          <button type="button" className={s.link} onClick={() => onPick(NOTICES)}>
            一覧に戻る
          </button>
          <span>発言 #{spot.message}</span>
        </div>
      ) : null}
      <Halted sys={sys} call={call} />
      <div ref={box} className={s.scroller}>
        <div ref={log} className={s.log} data-front={call.role === "supervisor" || undefined} aria-live="polite">
          {!messages ? <p className={s.empty}>{state.error ? "まだ読めていない。つながると出る。" : "読み込み中…"}</p> : null}
          {messages ? <Prompt key={callKey(call)} id={id} messages={messages} read={sys.readPrompt} stay={stay} hold={hold} /> : null}
          {messages && !messages.length && !mine ? <p className={s.empty}>記録はまだ無い</p> : null}
          <Self value={self}>
            <DetailSlot.Provider value={detail}>
              <Figures>
                {messages?.map((m) => {
                  const c = from(m);
                  const who = c === null ? ME : c === "supervisor" ? SUPERVISOR : c;
                  return (
                    <Row
                      key={m.id}
                      m={m}
                      name={"role" in who ? (partnerOf(who, state.status)?.name ?? roleName(who.role)) : who.name}
                      face={who.provider}
                      report={"role" in who ? (who.task_id ?? "") : m.sender_id ? who.name : ""}
                      title={noticeTitle(m, calls)}
                      to={replyTo(m, calls, isPartner(call))}
                      spot={spot?.message === m.id}
                      given={filesOf(files, "user", m.id)}
                      made={filesOf(files, "ai", m.id)}
                      load={sys.readFile}
                      place={callKey(call)}
                      id={id}
                      readAdded={sys.readAdded}
                      stay={stay}
                      hold={hold}
                      provider={call.provider}
                      p={progress[m.id]}
                      jobs={state.jobs}
                      onOpen={openSteps}
                      queued={m.status === "pending" && m.id !== wait[0].id}
                      onReuse={readOnly || c !== null || m.source === "system" ? undefined : (text) => reuse(id, text)}
                    >
                      {m.id === wait[0]?.id ? <Replying key={m.id} m={m} rousing={isRousing(call, m)} ticking={!state.error} asks={replyAsksUser(m, progress[m.id])} /> : null}
                    </Row>
                  );
                })}
              </Figures>
            </DetailSlot.Provider>
          </Self>
          <Card files={loose} load={sys.readFile} />
          {mine ? <Mine sent={mine} attached={attached} onRestore={() => restore(id)} /> : null}
        </div>
      </div>
    </>
  );
}

/** 動いている会話の入力欄 */
function Reply({ sys, call, active }: { sys: System; call: Call; active: boolean }) {
  const { state, send, setLater } = sys;
  const { id } = call;
  const { messages, progress } = state;
  const attached = sys.attached.filter((x) => x.to === id);
  // 返答中の発言。経過を読めているときだけ分かり、追加指示はこの番号に送る
  const now = replying(messages, progress);
  const able = state.capabilities?.find((c) => c.provider === call.provider && c.http);
  const steer = state.capabilities ? !!able?.steer : null;
  const way = sendWay(messages, progress, steer, attached.length > 0, state.later[id]);
  const readOnly = !!readOnlyReason(call);
  const name = partnerOf(call, state.status)?.name ?? callName(call);
  return (
    <>
      {now !== null && steer && !readOnly && !state.sending[id] && (state.drafts[id]?.trim() || attached.length) ? (
        // 書いている間だけ出す。帯の上の線に重ね、入力欄の上に段を増やさない
        <button type="button" className={s.later} aria-pressed={way.to === "next"} disabled={attached.length > 0} onClick={() => setLater(id, state.later[id] === now ? null : now)}>
          次の発言として送る
        </button>
      ) : null}
      <Write
        sys={sys}
        id={id}
        active={active}
        label={`${sys.machine && `${sys.machine} の `}${name}へ送る`}
        block={readOnly ? "この会話には送れない" : way.to === "wait" ? "読み込み中" : state.acting === id ? "再開中" : ""}
        files={state.files !== null && !readOnly}
        onSubmit={() => void send(id)}
      />
    </>
  );
}
const SUPERVISOR: Who = { name: "統括", provider: "claude" };

/** 会話の中の「返答中」と経過時間。rousing は休止からの復帰を待っているか、ticking は経過を進めるか（接続が切れている間は、続いているか分からない） */
function Replying({ m, rousing, ticking, asks }: { m: Message; rousing: boolean; ticking: boolean; asks: boolean }) {
  return (
    <p className={s.running}>
      <i className={s.lampInline} aria-hidden />
      {rousing ? "返答の準備中" : "返答中"}
      {asks ? <Turn /> : null}
      {m.started_at && ticking ? <BgElapsed at={m.started_at} /> : null}
    </p>
  );
}

/** 書きかけを id ごとに残す入力欄。block は送れない理由（送れるなら ""）、files は添付を受けるか */
export function Write({ sys, id, active, label, block, files = false, onSubmit }: { sys: System; id: string; active: boolean; label: string; block: string; files?: boolean; onSubmit: () => void }) {
  const { state, setDraft, tell, attach, detach } = sys;
  const sending = !!state.sending[id];
  const loading = state.sending[id]?.state === "uploading" || (!sending && sys.attached.some((x) => x.to === id && !x.id && !x.err));
  // 送っている発言の添付は、断られて戻るまで出さない
  const attached = sending ? [] : sys.attached.filter((x) => x.to === id);
  const why = whyNot(sys);
  const open = files && !why && !sending;
  const add = useCallback((xs: File[]) => attach(xs, id), [attach, id]);
  const dropping = usePasteDrop(active && open, add);
  const insert = useCallback((t: string) => setDraft(id, (d) => (d && !/\s$/.test(d) ? `${d} ${t}` : d + t)), [id, setDraft]);
  const mic = useMic(insert, tell, active);
  const missing = state.missing[id];
  return (
    <>
      {missing ? (
        <p className={s.missing} role="status">
          使えなくなった添付を外した。選び直す: <bdi>{missing.join("・")}</bdi>
        </p>
      ) : null}
      {sys.machine && state.error && !state.error.relogin ? (
        <p className={s.unsent} role="status">
          {sys.machine} につながっていない。書いた文は残り、つながったら送れる。
        </p>
      ) : null}
      <Composer
        value={state.drafts[id] ?? ""}
        onChange={(v) => setDraft(id, () => v)}
        onSubmit={onSubmit}
        block={why || (loading ? "添付を送信中" : sending ? "前の文を確認中" : block)}
        attached={attached}
        onAttach={files && !sending ? add : undefined}
        attachOff={why}
        onDetach={(k) => detach(k, id)}
        dropping={dropping}
        mic={mic}
        label={label}
      />
    </>
  );
}

/** 終わった会話に残った書きかけの文 */
export function Lost({ text }: { text: string }) {
  const [done, setDone] = useState(false);
  return (
    <div className={s.lost}>
      <p className={s.lostText}>{text}</p>
      <button
        type="button"
        onClick={async () => {
          await copyText(text);
          setDone(true);
        }}
      >
        {done ? "コピーした" : "書きかけの文をコピー"}
      </button>
    </div>
  );
}

const sameFiles = (a: readonly FileInfo[], b: readonly FileInfo[]) => a.length === b.length && a.every((f, i) => f.id === b[i].id);

type RowProps = { m: Message; name: string; face: string | null; report: string; title: string; to: string; spot: boolean; given: readonly FileInfo[]; made: readonly FileInfo[]; load: System["readFile"]; place: string; id: string; readAdded: System["readAdded"]; stay: (el: HTMLElement) => void; hold: () => void; provider: string; p: Progress | undefined; jobs: Jobs; onOpen?: (message: number) => void; queued: boolean; onReuse?: (text: string) => void; children: React.ReactNode };

/** 発言 1 件と、その経過と返答。name と face は発言した相手（Who と同じ）、given はその添付、made は返答の間に AI が渡したファイル、title は通知の行に出す題、to は返答の宛先（ユーザーなら ""）、spot は「システムの異常・未処理」から開いた発言か、place と id は開いている会話、p は読んだ経過、children は返答中の行 */
const Row = memo(
  function Row({ m, name, face, report, title, to, spot, given, made, load, place, id, readAdded, stay, hold, provider, p, jobs, onOpen, queued, onReuse, children }: RowProps) {
    // ほかの会話への返答は、生成途中から畳む（確定しても同じ行のままで、開閉が変わらない）。ユーザーへの答えや頼みごとが隠れないように、追加指示が入った返答と needs_user の印が付いた返答は畳まない。
    // 終わった返答に追加指示が入ったかは、経過を読むまで分からない。見える前に読むので、それまでは畳んでおく
    const asks = replyAsksUser(m, p);
    const fold = !!to && !asks && (p ? !p.steps.some((x) => x.kind === "steer" && x.state !== "failed") : m.status === "pending" || !m.step_count || !!onOpen);
    const text = m.status === "completed" ? (m.answer ?? "") : m.status === "pending" && fold ? (p?.draft ?? "") : "";
    return (
      <div className={s.said} data-message={m.id} data-spot={spot || undefined} tabIndex={spot ? -1 : undefined}>
        {report || (m.source === "system" && face === null) ? (
          <Notice m={m} report={report} title={title} bad={noticeFailed(m)} plain={noticePlain(m)} />
        ) : (
          <UserBubble who={{ name, provider: face }} text={m.text} at={m.received_at} waiting={queued} note={queued ? "順番待ち" : ""} asks={asksUser(m)} above={<Pictures files={given} load={load} />}>
            <Others files={given} load={load} />
          </UserBubble>
        )}
        {m.has_added ? <Added key={place} id={id} message={m.id} read={readAdded} stay={stay} hold={hold} /> : null}
        <Steps m={m} p={p} provider={provider} jobs={jobs} onOpen={onOpen} draft={!fold} onReuse={onReuse} />
        <Card files={made} load={load} />
        {m.status === "unknown" ? <p className={`${s.failedRow} ${s.unknownRow}`}>結果不明</p> : null}
        {m.status === "failed" ? (
          <p className={`${s.failedRow} ${m.reason === "interrupted" ? s.cutRow : ""}`}>
            {failWord(m)}
            {onReuse ? (
              <button type="button" className={s.link} onMouseDown={keepFocus} onClick={() => onReuse(m.text)}>
                入力欄に戻す
              </button>
            ) : null}
            {onReuse && given.length ? <span>添付は戻らない</span> : null}
          </p>
        ) : null}
        {fold || text.trim() ? (
          // 途中の文が経過に移って空になっても、畳んだ行は開閉を保つために隠すだけにする。生成途中の文は短い間隔で伸びるので、読み上げない
          <div data-answer hidden={!text.trim()} aria-live={m.status === "pending" ? "off" : undefined}>
            {fold ? <Notice m={m} text={text} report={to} /> : <Answer text={text} provider={provider} at={m.finished_at} note={to} asks={asks} />}
          </div>
        ) : null}
        {p?.steps.map((x) => (x.kind === "late" ? <Answer key={x.id} text={x.text} provider={provider} at={x.at} /> : null))}
        {children}
      </div>
    );
  },
  (a, b) => !a.children && !b.children && a.m === b.m && a.name === b.name && a.face === b.face && a.report === b.report && a.title === b.title && a.to === b.to && a.spot === b.spot && sameFiles(a.given, b.given) && sameFiles(a.made, b.made) && a.load === b.load && a.place === b.place && a.readAdded === b.readAdded && a.stay === b.stay && a.hold === b.hold && a.provider === b.provider && a.p === b.p && (a.jobs === b.jobs || !a.p) && !a.onOpen === !b.onOpen && a.queued === b.queued && !a.onReuse === !b.onReuse,
);

/** この画面で送って、まだ履歴に出ていない文。attached は、最初の発言の前に転送している添付 */
function Mine({ sent, attached, onRestore }: { sent: Sending; attached: System["attached"]; onRestore: () => void }) {
  const loading = sent.state === "uploading";
  return (
    <>
      <UserBubble text={sent.text} waiting note={(sent.steer === undefined ? "" : "返答中に追加・") + { uploading: "添付を転送中", sending: "送信中", sent: "送信済み", unknown: "未確認" }[sent.state]}>
        {sent.files ? <p className={s.note}>添付 {sent.files.length} 件</p> : null}
        {loading ? (
          <ul className={s.loads} aria-label="転送中の添付" aria-live="off">
            {attached.map((x) => (
              <li key={x.k}>
                <bdi>{x.name}</bdi>
                <span>{x.err ? "失敗" : `${x.percent}%`}</span>
              </li>
            ))}
          </ul>
        ) : null}
      </UserBubble>
      {loading ? (
        <p className={`${s.failedRow} ${s.cutRow}`}>
          転送が終わると送る
          <button type="button" className={s.link} onMouseDown={keepFocus} onClick={onRestore}>
            入力欄に戻す
          </button>
        </p>
      ) : null}
      {sent.state === "unknown" ? (
        <p className={s.failedRow} role="alert">
          届いたか不明
          <button type="button" className={s.link} title="履歴に出なければ戻す" onMouseDown={keepFocus} onClick={onRestore}>
            入力欄に戻す
          </button>
        </p>
      ) : null}
    </>
  );
}
