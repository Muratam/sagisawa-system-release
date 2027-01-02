/** PC 操作のダイアログ: 操作の確認、Child Session の終了の確認 */
import { useId, useRef, useState } from "react";
import { getReach, quitChildSession, type PcAsk } from "../core/api.ts";
import { Button } from "../shared/components/Button.tsx";
import { HostTag } from "../shared/components/Identity.tsx";
import { useHeld } from "../shared/useHeld.ts";
import { AskFacts, Fact } from "./AskFacts.tsx";
import { useModal } from "./modal.tsx";
import { canAct, isCut, whyNot, type Host } from "./parts.tsx";
import { AskButtons, Failed, MADE, askKey, profilesOf, type PcView } from "./Pc.tsx";
import { askNote, reachWord, UNTOLD, unusedWord, whoWord } from "./pcTexts.ts";
import { useLoaded } from "./usePcData.ts";
import p from "./pc.module.css";

/** 開いている間だけ描く */
export function PcDialog({ view, hosts, onClose }: { view: PcView; hosts: readonly Host[]; onClose: () => void }) {
  const host = hosts.find((h) => h.sys.machine === view.machine);
  if (view.kind === "ask") return <AskDialog view={view} host={host} onClose={onClose} />;
  if (!host) return null;
  return <QuitDialog host={host} onClose={onClose} />;
}

/** keep の間は、外側と Esc では閉じない（書きかけを失わない）。foot は、中身を送っても下に残す */
export function Frame({ title, tag = "", keep = false, foot, onClose, children }: { title: string; tag?: string; keep?: boolean; foot?: React.ReactNode; onClose: () => void; children: React.ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  const head = useId();
  useModal(ref, onClose);
  return (
    // 外側を押しても閉じる。中身は .frame が覆うので、dialog 自身が押されるのは外側だけ
    <dialog ref={ref} className={p.dialog} aria-labelledby={head} closedby={keep ? "none" : "closerequest"} onCancel={(e) => keep && e.preventDefault()} onPointerDown={(e) => !keep && e.target === e.currentTarget && ref.current?.close()}>
      <div className={p.frame}>
        <header className={p.dialogHead}>
          <h2 id={head}>{title}</h2>
          <HostTag name={tag} />
          <Button small kind="quiet" icon="close" className={p.end} aria-label="閉じる" onClick={() => ref.current?.close()} />
        </header>
        <div className={p.body} tabIndex={-1}>
          {children}
        </div>
        {foot ? <footer className={p.foot}>{foot}</footer> : null}
      </div>
    </dialog>
  );
}

/** 操作の確認。右の欄からも「確認が要るもの」からも開く。ほかの画面で答えたか内容が変わったら、開いたままそれを伝える */
function AskDialog({ view, host, onClose }: { view: Extract<PcView, { kind: "ask" }>; host: Host | undefined; onClose: () => void }) {
  const state = host?.pc.state;
  const ask = state?.status?.asks.find((x) => (view.request ? x.request_ids.includes(view.id) : x.id === view.id));
  // 答えて一覧から外れた後も、失敗の理由を出せるように覚える
  const [first, setFirst] = useState(ask);
  if (ask && !first) setFirst(ask);
  const key = askKey((ask ?? first)?.id ?? "");
  const close = () => {
    host?.pc.clear(key);
    onClose();
  };
  const missing = !host
    ? `ここからは ${view.host} に直接接続できません。${view.host} か、そこに直接つながるホストの Web UI で「PC操作」を開いて回答してください。`
    : state?.old
      ? `${view.host} の鷺沢システムを更新してください。更新までは、操作先の Chrome 拡張かタスクトレイの「確認待ち」で回答してください。`
      : state?.status
        ? state.error || isCut(host)
          ? `${view.host} の状態を取得できません。接続を確かめてから開き直してください。`
          : "回答済みか、依頼が取り消されたか、内容が変わりました。「確認待ち」で最新の依頼を確認してください。"
        : isCut(host)
          ? `${view.host} との接続が切れています。再接続後に開き直してください。`
          : state?.error
            ? `${view.host} の状態を取得できませんでした（${state.error.message}）。`
            : "読み込み中…";
  return (
    <Frame title="操作の確認" onClose={close}>
      {host ? <Failed pc={host.pc} name={key} /> : null}
      {host && ask ? <AskBody host={host} ask={ask} changed={!!first && first.revision !== ask.revision && !ask.answer} onDone={close} /> : <p className={p.lead}>{missing}</p>}
    </Frame>
  );
}

/** 全部を読んでから答えるように、ボタンは中身の後に続ける（中身だけを別に送る枠は作らない） */
function AskBody({ host, ask, changed, onDone }: { host: Host; ask: PcAsk; changed: boolean; onDone: () => void }) {
  // アプリの許可が及ぶ別のホスト。後から届いて下のボタンがずれるので、その直後も押せなくする
  const lasting = ask.feature === "computer_use" && (ask.needs === "read" || ask.needs === "operate");
  const at = host.sys.state.status?.instance ?? "";
  const reach = useLoaded(`${at} ${lasting}`, async () => (lasting ? getReach(at) : []));
  const held = useHeld(JSON.stringify([ask.id, ask.revision, changed, reach.data, !!reach.error]));
  const stale = isCut(host) ? "切断前の内容を表示しています。再接続するまで回答できません。" : host.pc.state.error ? `更新できませんでした。前回の内容を表示しています（${host.pc.state.error.message}）。` : "";
  return (
    <>
      {stale ? <p className={p.stale}>{stale}</p> : null}
      {changed ? <p className={p.stale}>内容が変わりました。もう一度確認してから回答してください。</p> : null}
      <AskFacts ask={ask} who={whoWord(ask)}>
        <Fact name="操作先">
          {host.name}（{ask.feature === "chrome" ? (profilesOf(host.pc.state.status).find((x) => x.id === ask.profile_id)?.name ?? "Chrome") : "アプリ"}）
        </Fact>
      </AskFacts>
      {ask.needs_grant ? <p className={p.stale}>このサイトには Chrome の許可も必要です。操作先の Chrome で拡張「鷺沢システム」を開き、「Chrome で許可する」を押してください。</p> : null}
      {ask.answer ? <p className={p.lead}>{unusedWord(ask.expires_at)}</p> : <p className={p.note}>{askNote(ask)}{reach.data ? reachWord(reach.data) : reach.error ? "許可の対象となる別のホストを取得できませんでした。" : ""}</p>}
      {ask.request_ids.length || ask.needs === "stream" ? null : <p className={p.note}>{UNTOLD}</p>}
      <div className={p.answers}>
        <AskButtons host={host} ask={ask} held={held} onDone={onDone} />
      </div>
    </>
  );
}

function QuitDialog({ host, onClose }: { host: Host; onClose: () => void }) {
  const { pc, sys } = host;
  const quit = async () => {
    await pc.act("child_session", "Child Session を終了", (at) => quitChildSession(at, MADE));
    onClose();
  };
  return (
    <Frame title="Child Session を終了" tag={host.name} onClose={onClose}>
      <p className={p.lead}>Child Session のアプリがすべて閉じます。<b>保存していない内容は失われます。</b></p>
      <div className={p.answers}>
        <Button onClick={onClose}>やめる</Button>
        <Button kind="danger" title={whyNot(sys)} disabled={!canAct(sys) || pc.state.acting.includes("child_session")} onClick={() => void quit()}>
          保存せずに終了
        </Button>
      </div>
    </Frame>
  );
}
