/** PC 操作のダイアログ: 操作の確認、裏の画面の終了の確認 */
import { useId, useRef, useState } from "react";
import { getApps, quitBack, type PcAsk } from "../core/api.ts";
import { hhmm, sizeText } from "../core/format.ts";
import { needsWord } from "../core/model.ts";
import { Button } from "../shared/components/Button.tsx";
import { HostTag } from "../shared/components/Identity.tsx";
import { Icon } from "../shared/icons/Icon.tsx";
import { useHeld } from "../shared/useHeld.ts";
import { useModal } from "./modal.tsx";
import { canAct, isCut, whyNot, type Host } from "./parts.tsx";
import { AskButtons, Failed, MADE, askKey, profilesOf, type PcView } from "./Pc.tsx";
import { askNote, reachWord, whoWord } from "./pcTexts.ts";
import { useLoaded } from "./usePcData.ts";
import p from "./pc.module.css";

/** 開いている間だけ描く */
export function PcDialog({ view, hosts, onClose }: { view: PcView; hosts: readonly Host[]; onClose: () => void }) {
  const host = hosts.find((h) => h.sys.machine === view.machine);
  if (view.kind === "ask") return <AskDialog view={view} host={host} onClose={onClose} />;
  if (!host) return null;
  return <QuitDialog host={host} onClose={onClose} />;
}

function Frame({ title, tag = "", onClose, children }: { title: string; tag?: string; onClose: () => void; children: React.ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  const head = useId();
  useModal(ref, onClose);
  return (
    // 外側を押しても閉じる。中身は .frame が覆うので、dialog 自身が押されるのは外側だけ
    <dialog ref={ref} className={p.dialog} aria-labelledby={head} onPointerDown={(e) => e.target === e.currentTarget && ref.current?.close()}>
      <div className={p.frame}>
        <header className={p.dialogHead}>
          <h2 id={head}>{title}</h2>
          <HostTag name={tag} />
          <Button small kind="quiet" icon="close" className={p.end} aria-label="閉じる" onClick={() => ref.current?.close()} />
        </header>
        <div className={p.body} tabIndex={-1}>
          {children}
        </div>
      </div>
    </dialog>
  );
}

const Fact = ({ name, children }: { name: string; children: React.ReactNode }) => (
  <div>
    <dt>{name}</dt>
    <dd>{children}</dd>
  </div>
);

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
  const { content } = ask;
  // アプリの許可が及ぶ別のホスト。後から届いて下のボタンがずれるので、その直後も押せなくする
  const lasting = ask.feature === "computer_use" && (ask.needs === "read" || ask.needs === "operate");
  const at = host.sys.state.status?.instance ?? "";
  const reach = useLoaded(`${at} ${lasting}`, async () => (lasting ? (await getApps(at)).hosts : []));
  const held = useHeld(JSON.stringify([ask.id, ask.revision, changed, reach.data, !!reach.error]));
  const stale = isCut(host) ? "切断前の内容を表示しています。再接続するまで回答できません。" : host.pc.state.error ? `更新できませんでした。前回の内容を表示しています（${host.pc.state.error.message}）。` : "";
  return (
    <>
      {stale ? <p className={p.stale}>{stale}</p> : null}
      {changed ? <p className={p.stale}>内容が変わりました。もう一度確認してから回答してください。</p> : null}
      <dl className={p.facts}>
        <Fact name="依頼元">
          <bdi>{whoWord(ask)}</bdi>
        </Fact>
        <Fact name="操作先">
          {host.name}（{ask.feature === "chrome" ? (profilesOf(host.pc.state.status).find((x) => x.id === ask.profile_id)?.name ?? "Chrome") : "アプリ"}）
        </Fact>
        <Fact name="対象">
          <bdi>{ask.target_name}</bdi>
          {ask.origin ? <bdi className={p.origin}>{ask.origin}</bdi> : null}
        </Fact>
        {ask.inside_sites.length ? (
          <Fact name="場所">
            <bdi>{ask.inside_sites.join(" › ")}</bdi> のページに埋め込まれた枠の中
          </Fact>
        ) : null}
        <Fact name="依頼内容">
          <bdi>{content?.action || needsWord({ needs: ask.needs, action: null })}</bdi>
        </Fact>
      </dl>
      {content?.final ? (
        <p className={p.final}>
          <Icon name="warn" className={p.mark} />
          この操作は元に戻せない場合があります。
        </p>
      ) : null}
      {content ? <Content content={content} /> : null}
      {ask.needs_grant ? <p className={p.stale}>このサイトには Chrome の許可も必要です。操作先の Chrome で拡張「鷺沢システム」を開き、「Chrome で許可する」を押してください。</p> : null}
      {ask.answer ? <p className={p.lead}>許可済みです。まだ使われていません{ask.expires_at ? `（期限 ${hhmm(ask.expires_at)}）` : ""}。</p> : <p className={p.note}>{askNote(ask)}{reach.data ? reachWord(reach.data) : reach.error ? "許可の対象となる別のホストを取得できませんでした。" : ""}</p>}
      {ask.request_ids.length || ask.needs === "stream" ? null : <p className={p.note}>会話には自動で通知されません。続ける場合は回答後に会話で頼んでください。</p>}
      <div className={p.answers}>
        <AskButtons host={host} ask={ask} held={held} onDone={onDone} />
      </div>
    </>
  );
}

function Content({ content: { title, text, fields, files = [], omitted_count: omitted, is_partial: partial } }: { content: NonNullable<PcAsk["content"]> }) {
  const any = title || text || fields.length || files.length;
  return (
    <section className={p.content} aria-label="内容">
      <h3>内容</h3>
      {title ? (
        <p>
          <bdi>{title}</bdi>
        </p>
      ) : null}
      {files.length ? (
        <ul>
          {files.map((x, i) => (
            <li key={i} className={p.file}>
              <Icon name="file" className={p.mark} />
              <bdi>{x.name}</bdi>（{sizeText(x.size)}）
            </li>
          ))}
        </ul>
      ) : null}
      {fields.length ? (
        <dl>
          {fields.map((x, i) => (
            <div key={i}>
              <dt>
                <bdi>{x.name || "名前のない項目"}</bdi>
              </dt>
              <dd data-empty={!x.value || undefined}>{x.value || "（空）"}</dd>
            </div>
          ))}
        </dl>
      ) : null}
      {text ? <p className={p.long}>{text}</p> : null}
      {any ? null : <p className={p.note}>表示できる内容はありません。</p>}
      {omitted ? (
        <p className={p.lack}>
          <Icon name="warn" className={p.mark} />
          このほかに {omitted} 項目を省略しています。
        </p>
      ) : null}
      {partial ? (
        <p className={p.lack}>
          <Icon name="warn" className={p.mark} />
          画面の部品が多いため、一部しか読み取れませんでした。操作先で内容を確認してください。
        </p>
      ) : null}
    </section>
  );
}

function QuitDialog({ host, onClose }: { host: Host; onClose: () => void }) {
  const { pc, sys } = host;
  const quit = async () => {
    await pc.act("back", "裏の画面を終了", (at) => quitBack(at, MADE));
    onClose();
  };
  return (
    <Frame title="裏の画面を終了" tag={host.name} onClose={onClose}>
      <p className={p.lead}>裏の画面のアプリがすべて閉じます。<b>保存していない内容は失われます。</b></p>
      <div className={p.answers}>
        <Button onClick={onClose}>やめる</Button>
        <Button kind="danger" title={whyNot(sys)} disabled={!canAct(sys) || pc.state.acting.includes("back")} onClick={() => void quit()}>
          保存せずに終了
        </Button>
      </div>
    </Frame>
  );
}
