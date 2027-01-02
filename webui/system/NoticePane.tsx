/** 右の欄の知らせから開く一覧: 確認が要るもの（TurnPane）と、システムの異常・未処理（NoticePane）。全部のホストの分をまとめ、読んだ状態から出す。ここでできる操作は、操作の確認を開くことと、その取り消しだけ */
import { isValidElement, useCallback, useState } from "react";
import { Icon } from "../shared/icons/Icon.tsx";
import { chatWhen } from "./chats.ts";
import { hhmm } from "../core/format.ts";
import type { Call, PermissionRequest, Task } from "../core/api.ts";
import { JobRow, JobSlot } from "./Job.tsx";
import { useMinute } from "./Lists.tsx";
import { callName, callState, featureName, leadOf, leftWord, needsWord, noticesOf, partnerOf, permissionPlace, providerName, questionOf, questionTarget, shortName, taskTitle, turnsOf, waitsFor, type Alert, type Notices, type QuestionTarget } from "../core/model.ts";
import { requestId } from "../core/session.ts";
import { Face, Line, PartnerFace, canAct, isCut, jobSource, urlOf, useIcon, whyNot, type Host, type Open, type System } from "./parts.tsx";
import type { OnView } from "./Pc.tsx";
import s from "./system.module.css";

/** 一覧の画面の枠。unknown は今のことを確かめられないホストで、いる間は「なし」と言わない。empty は、出すものが無いか */
function Board({ title, hosts, unknown, empty, children }: { title: string; hosts: readonly Host[]; unknown: readonly Host[]; empty: boolean; children: React.ReactNode }) {
  return (
    <div className={s.scroller}>
      <article className={s.task} aria-label={title}>
        <h2 className={s.taskHead}>{title}</h2>
        {unknown.map((h) => (
          <p key={h.sys.machine} className={s.note}>
            {hosts.length > 1 ? `${h.name} は` : ""}
            {isCut(h) ? "つながっていないので、確認できない" : "読み込み中"}
          </p>
        ))}
        {empty && !unknown.length ? <p className={s.note}>なし</p> : null}
        {children}
      </article>
    </div>
  );
}

/** 同じ種類の行と件数。1 件も無ければ出さない。note は見出しの下の案内 */
function Group({ title, note = "", lines }: { title: string; note?: string; lines: readonly React.ReactNode[] }) {
  if (!lines.length) return null;
  return (
    <section aria-label={title}>
      <h3>
        {title}（{lines.length}）
      </h3>
      {note ? <p className={s.note}>{note}</p> : null}
      <ul className={s.rows}>
        {lines.map((x, i) => (
          <li key={(isValidElement(x) && x.key) || i}>{x}</li>
        ))}
      </ul>
    </section>
  );
}

/** 確認が要るもの: ユーザーの対応待ち（turnsOf）だけを出す。タスクは質問の全文まで出し、押すと担当の統括の会話へ、チャットとパートナーと操作の許可待ちはその会話へ移る。切れているホストの分は、前回の内容に「切断中」を付ける */
export function TurnPane({ hosts, onOpen, onView }: { hosts: readonly Host[]; onOpen: Open; onView: OnView }) {
  const parts = hosts.map((host) => ({ host, ...turnsOf(host.sys.state) }));
  return (
    <Board title="確認が要るもの" hosts={hosts} unknown={hosts.filter((h) => !h.sys.state.status)} empty={!parts.some((x) => x.count)}>
      <Group
        title="質問のあるタスク"
        lines={parts.flatMap(({ host, tasks }) =>
          tasks.map((t) => {
            const { sys } = host;
            const lead = leadOf(t, sys.state.calls, sys.state.status?.supervisor.front_id) ?? "";
            const word = isCut(host) ? CUT_WORD : `担当 ${t.supervisor_id}`;
            return <Line key={`${sys.machine}/${t.id}`} face={<Icon name="agent" className={s.rowIcon} />} lamp="ask" id={t.id} name={taskTitle(t)} host={host} text={questionOf(t)} word={word} label={[`${t.id}: ${taskTitle(t)}`, word, questionOf(t)].join("・")} href={urlOf(sys, lead)} onClick={() => onOpen(sys, lead)} />;
          }),
        )}
      />
      <Group title="返事を待つ会話" lines={parts.flatMap(({ host, calls }) => calls.map((c) => <TurnCall key={`${host.sys.machine}/${c.id}`} host={host} call={c} onOpen={onOpen} />))} />
      <Group title="操作の許可待ち" note="「確認する」で「PC操作」と同じ確認画面が開きます。「取り消す」は会話への通知だけを止めます。" lines={parts.flatMap(({ host, requests }) => requests.map((x) => <TurnRequest key={`${host.sys.machine}/${x.id}`} hosts={hosts} host={host} x={x} onOpen={onOpen} onView={onView} />))} />
    </Board>
  );
}

const CUT_WORD = "切断中";

/** チャットかパートナーの顔。会話がまだ読めていなければ、チャットの絵 */
function TurnFace({ sys, call }: { sys: System; call: Call | undefined }) {
  const partner = call && partnerOf(call, sys.state.status);
  const icon = useIcon(sys, partner);
  if (!call) return <Icon name="chats" className={s.rowIcon} />;
  return partner ? <PartnerFace icon={icon} className={s.rowIcon} /> : <Face provider={call.provider} className={s.rowIcon} />;
}

/** ユーザーの返事を待っているチャットかパートナーの 1 行 */
function TurnCall({ host, call, onOpen }: { host: Host; call: Call; onOpen: Open }) {
  const { sys } = host;
  const now = useMinute();
  const name = partnerOf(call, sys.state.status)?.name ?? call.title ?? "";
  const word = isCut(host) ? CUT_WORD : "";
  const when = chatWhen(call.updated_at, now);
  return <Line face={<TurnFace sys={sys} call={call} />} lamp="ask" id={shortName(call)} name={name} host={host} word={word} when={when} label={[callName(call), name, word, when].filter(Boolean).join("・")} href={urlOf(sys, call.id)} onClick={() => onOpen(sys, call.id)} />;
}

/** 操作の許可待ちの 1 行。押すと依頼元の会話へ移り、「確認する」で操作先のホストの確認を開く。host は会話のあるホストで、操作先のホストは文の中に出す */
function TurnRequest({ hosts, host, x, onOpen, onView }: { hosts: readonly Host[]; host: Host; x: PermissionRequest; onOpen: Open; onView: OnView }) {
  const { sys } = host;
  const { calls, acting, failed } = sys.state;
  const now = useMinute();
  // 狭い幅でも文が細くならないように、切断中は時刻の代わりに出す
  const word = isCut(host) ? CUT_WORD : chatWhen(x.at, now);
  const texts = [permissionPlace(x), `${needsWord(x)}の許可待ち`];
  const id = requestId(x.id);
  // ホストが 1 つなら、名前を読めていなくても操作先はこのホスト
  const to = hosts.find((h) => h.name === x.host) ?? (hosts.length === 1 ? hosts[0] : null);
  return (
    <>
      <div className={`${s.rowItem} ${s.requestItem}`}>
        <Line face={<TurnFace sys={sys} call={calls.find((c) => c.id === x.conversation_id)} />} lamp="ask" id={x.conversation_id} name={featureName(x)} host={host} text={texts.join("\n")} word={word} label={[x.conversation_id, featureName(x), ...texts, word].filter(Boolean).join("・")} href={urlOf(sys, x.conversation_id)} onClick={() => onOpen(sys, x.conversation_id)} />
        <button type="button" className={s.withdraw} aria-label={`${x.conversation_id} の許可待ちを確認する`} onClick={() => onView({ kind: "ask", machine: to?.sys.machine ?? null, host: x.host, request: true, id: x.id })}>
          確認する
        </button>
        <button type="button" className={s.withdraw} aria-label={`${x.conversation_id} の許可待ちを取り消す`} title={whyNot(sys)} disabled={!canAct(sys) || acting !== null} onClick={() => void sys.cancel(x.id)}>
          {acting === id ? "取り消し中…" : "取り消す"}
        </button>
      </div>
      {failed[id] ? (
        <p className={s.bad} role="alert">
          {failed[id]}
        </p>
      ) : null}
    </>
  );
}

/** onSpot は、発言を開くときに使う（会話を開く onOpen と同じく、所属先のホストへ移る） */
type Props = { hosts: readonly Host[]; onOpen: Open; onSpot: (sys: System, conversation: string, message: number) => void };

/** システムの異常・未処理（noticesOf）を、種類ごとにまとめる。会話の行を押すとその会話へ移り、コマンドの行はその場で開く。タスクは質問・報告の文まで出し、担当の統括の会話へ移る */
export function NoticePane({ hosts, onOpen, onSpot }: Props) {
  // 開いているコマンドの行（「ホスト/番号」）。知らせ終えて一覧から外れても、開いている間は消さない
  const [opened, setOpened] = useState<readonly string[]>([]);
  const onJob = useCallback((key: string, on: boolean) => setOpened((x) => (x.includes(key) === on ? x : on ? [...x, key] : x.filter((y) => y !== key))), []);
  const parts = hosts.map((host) => partOf(host, noticesOf(host.sys.state), opened, { onOpen, onSpot, onJob }));
  const known = parts.filter((p) => p !== null);
  const unsure = known.reduce((n, p) => n + p.x.unsure, 0);
  const group = (title: string, of: (p: (typeof known)[number]) => React.ReactNode[]) => <Group title={title} lines={known.flatMap(of)} />;
  return (
    <Board title="システムの異常・未処理" hosts={hosts} unknown={hosts.filter((_, i) => !parts[i])} empty={!unsure && !known.some((p) => p.x.count || p.jobs.length)}>
      {unsure ? <p className={s.note}>片付いたか分からないもの {unsure} 件</p> : null}
      {group("統括の異常と返答の失敗", (p) => p.alerts)}
      {group("チャットの返答なし・結果不明", (p) => p.chats)}
      {group("終了した会話の未処理の発言", (p) => p.ended)}
      {group("結果不明のコマンド", (p) => p.jobs)}
      {group("統括の判断待ち", (p) => p.asked)}
      {group("宛先不明の判断待ち", (p) => p.unknown)}
      {group("未配信の報告", (p) => p.reports)}
      {group("開始待ちの依頼", (p) => p.unstarted)}
    </Board>
  );
}

/** 1 つのホストの分の行。key は、ほかのホストの同じ番号と重ならないように、ホストの名前から始める */
function partOf(host: Host, x: Notices | null, opened: readonly string[], { onOpen, onSpot, onJob }: Pick<Props, "onOpen" | "onSpot"> & { onJob: (key: string, on: boolean) => void }) {
  if (!x) return null;
  const { sys } = host;
  const { calls, tasks, jobs, details, status } = sys.state;
  const at = (key: string | number) => `${sys.machine}/${key}`;
  const alertLine = (a: Alert) => {
    const call = calls.find((c) => c.id === a.id);
    const word = a.kind === "call" && call ? callState(call).word : "";
    const name = a.kind === "call" && call ? callName(call) : a.text;
    const meta = a.kind === "handover" ? `表は ${a.id} のまま` : a.kind === "front" ? `${a.id}・タスクの報告は届かない` : "";
    return (
      <Line
        key={at(a.key)}
        face={call ? <Face provider={call.provider} className={s.rowIcon} /> : <Icon name="bot" className={s.rowIcon} />}
        lamp="bad"
        id=""
        name={name}
        host={host}
        note={meta}
        word={word}
        current={false}
        label={[name, a.kind === "call" && call ? providerName(call.provider) : meta, word].filter(Boolean).join("・")}
        onClick={() => onOpen(sys, call?.id ?? "")}
      />
    );
  };
  const taskLine = (t: Task, { note = "", text = "", word }: { note?: string; text?: string; word: string }) => {
    const title = `${t.id}: ${taskTitle(t)}`;
    return <Line key={at(t.id)} face={<Icon name="agent" className={s.rowIcon} />} id={t.id} name={taskTitle(t)} host={host} note={note} text={text} word={word} current={false} label={[title, note, word, text].filter(Boolean).join("・")} onClick={() => onOpen(sys, leadOf(t, calls, status?.supervisor.front_id) ?? "")} />;
  };
  const endedLine = ({ call, first, count }: Notices["ended"][number]) => {
    const meta = `発言 #${first.id}${count > 1 ? ` ほか ${count - 1} 件` : ""}`;
    const word = leftWord(first);
    return (
      <Line
        key={at(call.id)}
        face={<Face provider={call.provider} className={s.rowIcon} />}
        lamp="bad"
        id=""
        name={callName(call)}
        host={host}
        note={meta}
        word={word}
        current={false}
        label={[callName(call), providerName(call.provider), meta, word].join("・")}
        onClick={() => onSpot(sys, call.id, first.id)}
      />
    );
  };
  const after = (t: Task) => {
    const waits = waitsFor(t, tasks);
    return waits.length ? `${waits.join("、")} の後` : "";
  };
  // 右端は担当の番号で、回答を待つ相手ではない。相手は見出しで分ける
  const asking = (target: QuestionTarget) => x.questions.filter((t) => questionTarget(t) === target).map((t) => taskLine(t, { text: questionOf(t), word: `担当 ${t.supervisor_id}` }));
  const own = opened.filter((key) => key.startsWith(at(""))).map((key) => Number(key.slice(at("").length)));
  const lost = [...new Set([...x.lost, ...own])].sort((a, b) => b - a);
  return {
    x,
    alerts: x.alerts.map(alertLine),
    chats: x.chats.map(alertLine),
    ended: x.ended.map(endedLine),
    jobs: lost.map((n) => <LostJob key={at(n)} host={host} number={n} note={[host.tag, (jobs[n] ?? details[n])?.conversation_id, hhmm((jobs[n] ?? details[n])?.started_at)].filter(Boolean).join("・")} onJob={onJob} onOpen={onOpen} />),
    asked: asking("supervisor"),
    unknown: asking("unknown"),
    reports: x.reports.map((t) => taskLine(t, { text: t.report?.text.trim(), word: `宛先 ${t.report?.supervisor_id ?? t.supervisor_id}` })),
    unstarted: x.unstarted.map((t) => taskLine(t, { note: after(t), word: `担当 ${t.supervisor_id}` })),
  };
}

/** 結果不明のコマンドの 1 行。入力と出力は、そのホストから読む */
function LostJob({ host: { sys }, number, note, onJob, onOpen }: { host: Host; number: number; note: string; onJob: (key: string, on: boolean) => void; onOpen: Open }) {
  const { machine } = sys;
  const told = useCallback((n: number, on: boolean) => onJob(`${machine}/${n}`, on), [machine, onJob]);
  return (
    <JobSlot.Provider value={jobSource(sys, (id) => onOpen(sys, id))}>
      <JobRow number={number} note={note} onOpen={told} />
    </JobSlot.Provider>
  );
}
