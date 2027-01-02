import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { SystemError, type Call, type Choice, archivePut, messagePost, filePost, partPut, refused, resumePost, settingsPut, startPost, steerPost, type FileInfo, type Job, type JobDetail, type Message, type Progress, type Status, type Step, type Supervisor, type Task, type Work } from "./api.ts";
import { KEEP, STARTABLE, addDraft, alertMark, alertsOf, archivable, arrived, canOperate, carryDraft, diffOf, filesOf, isReplaced, type Jobs, knownAlerts, nextLead, noticesOf, pickOf, placeFound, placeOf, questionTarget, readOnlyReason, readSaved, relink, replying, replyTo, resumeBlock, type Saved, savedOf, type Sending, sendWay, settleChanges, staleJobs, startBlock, steered, takeBack, taskState, turnsOf, withError } from "./model.ts";

const AT = "2026-12-26T00:00:00.000+00:00";
const INST = "0123456789abcdef".repeat(2);
const LINK = "00112233445566778899aabbccddeeff";
const msg = (id: number, text: string, over: Partial<Message> = {}): Message => ({ id, source: "user", text, status: "completed", answer: "はい", received_at: AT, started_at: AT, finished_at: AT, reason: null, step_count: 0, resets_at: null, sender_id: null, has_added: false, extra: false, reply: null, ...over });
const chat: Call = { id: "C1", task_id: null, partner_id: null, role: "chat", provider: "claude", running: true, message_count: 1, resumable: false, model: "", effort: "", writable: true, updated_at: null, link: LINK, archived: false, title: null, ending: null, activity: "awake", waiting_message_ids: [], bad: null, left: null, active_at: null, changed_event_id: 1, started_event_id: 1, settled: null, task: null };
const sup = (over: Partial<Supervisor> = {}): Supervisor => ({ front_id: null, front_running: false, handover: null, handover_failed: false, start_failure: null, next_provider: null, ...over });
const work = (stage: string, over: Partial<Work> = {}): Work => ({ stage, question: "", question_target: null, places: [], after_task_ids: [], branch: "", ...over });
const task = (number: string, over: Partial<Task> = {}): Task => ({ id: number, request: "依頼", short: null, supervisor_id: "SV1", completed: false, work: work("working"), delivered: false, progress: null, report: null, receiver_id: null, reopened: false, past: [], wanted: false, active_at: null, ...over });
const file = (id: string, over: Partial<FileInfo> = {}): FileInfo => ({ id, conversation_id: "C1", source: "user", name: "a.txt", size: 1, type: "application/octet-stream", received: 1, ready: true, message_ids: [], ...over });
const step = (id: number, over: Partial<Step> = {}): Step => ({ id, kind: "text", state: "done", at: "2026-12-26T00:00:00.000+00:00", ended_at: null, text: "", tool: "", background: false, returncode: null, job_id: null, ...over });
const prog = (message: number, over: Partial<Progress> = {}): Progress => ({ conversation_id: "C1", message_id: message, status: "completed", draft: "", steps: [], omitted_count: 0, hidden_count: 0, ...over });
const detail = (number: number, over: Partial<JobDetail> = {}): JobDetail => ({ id: number, state: "running", returncode: null, description: "説明", command: "true", conversation_id: "C1", started_at: "2026-12-26T00:00:00.000+00:00", finished_at: null, size: 0, stopped_by: null, ...over });
const job = (number: number, state: Job["state"]): Job => ({ id: number, state, conversation_id: "C1", description: "", started_at: AT });
const able = { provider: "claude", http: true, logged_in: true, tools: ["shell"], switch: "next" as const, accepts_images: true, steer: true };
const opus = { id: "claude-opus-5-6", name: "Opus", efforts: ["low", "high"], resolved: "claude-opus-5-6", default: "high" };
const choices = { models: [opus], model: opus.id, effort: "high" };
const NEXT = "fedcba9876543210".repeat(2);

describe("書き込みにランタイムの識別子を付ける（再起動で同じ番号が別の会話になっても、送らない）", () => {
  it("起動・送信の要求は、渡した識別子と宛先の会話を持つ", () => {
    const inst = INST;
    const posts = [startPost(inst, "claude", { model: "", effort: "" }), messagePost(inst, "A2", "a")];
    assert.deepEqual(posts.map((p) => p.path), ["/conversations", "/conversations/A2/messages"]);
    assert.deepEqual(posts.map((p) => JSON.parse(p.init.body)), [{ role: "chat", provider: "claude" }, { text: "a" }]);
    for (const p of posts) {
      assert.equal(p.init.method, "POST");
      assert.equal(p.init.headers["X-Sagisawa-Instance"], inst);
    }
  });
});

describe("返答の宛先", () => {
  const calls = [chat, { ...chat, id: "SV1", role: "supervisor" }, { ...chat, id: "A7", task_id: "T5", role: "worker" }] as const;
  const to = (over: Partial<Message> = {}) => replyTo(msg(1, "", over), calls);
  const system = { source: "system" } as const;
  const returned = { reply: { state: "returned" } } as const;

  it("別のホストの統括からの依頼への返答は、その統括宛て。返事への返答は相手に届かないので、ユーザー宛て", () => {
    const asked = { ...system, metadata: { kind: "peer_request", host: "desktop-pc", conversation_id: "SV3" } } as const;
    assert.equal(to(asked), "→ desktop-pc 統括");
    assert.equal(to({ ...asked, status: "pending", answer: null }), "→ desktop-pc 統括");
    assert.equal(to({ ...system, metadata: { kind: "peer_reply", host: "desktop-pc", conversation_id: "SV3" } }), "");
    assert.equal(to({ ...system, metadata: { kind: "peer_reply", host: "desktop-pc", failed: true } }), "");
  });

  it("ユーザーの発言とランタイムの通知への返答はユーザー宛てで、ワーカーの報告とチャットの依頼への返答はその番号宛て", () => {
    assert.equal(to(), "");
    assert.equal(to({ ...system, metadata: { kind: "report", task_id: "T5" } }), "");
    assert.equal(to({ ...system, ...returned, sender_id: "A7" }), "→ T5");
    assert.equal(to({ ...system, ...returned, sender_id: "C1" }), "→ C1");
    assert.equal(to({ ...system, sender_id: "C1", reply: { state: "missed" } }), "→ C1 届いていない");
    assert.equal(to({ ...system, sender_id: "SV1", reply: { state: "unneeded" } }), "");
  });
});

it("添付の要求も、渡した識別子と宛先を持つ", () => {
  const posts = [filePost(INST, "SV1", "a.txt", 3), partPut(INST, "f1", 0, "YWJj"), messagePost(INST, "SV1", "", ["f1"])];
  assert.deepEqual(posts.map((p) => [p.init.method, p.path, JSON.parse(p.init.body)]), [
    ["POST", "/conversations/SV1/attachments", { name: "a.txt", size: 3 }],
    ["PUT", "/attachments/f1/data", { offset: 0, data: "YWJj" }],
    ["POST", "/conversations/SV1/messages", { text: "", file_ids: ["f1"] }],
  ]);
  for (const p of posts) assert.equal(p.init.headers["X-Sagisawa-Instance"], INST);
});

it("再開と設定の変更の要求も、渡した識別子と宛先を持ち、起動と再開では選んだ項目だけを送る", () => {
  const posts = [resumePost(INST, "SV1", { model: "", effort: "" }), resumePost(INST, "C2", { model: "", effort: "low" }), settingsPut(INST, "SV1", { model: "", effort: "high" }), startPost(INST, "codex", { model: "opus", effort: "" })];
  assert.deepEqual(posts.map((p) => [p.init.method, p.path, JSON.parse(p.init.body)]), [
    ["POST", "/conversations/SV1/resume", {}],
    ["POST", "/conversations/C2/resume", { effort: "low" }],
    ["PUT", "/conversations/SV1/settings", { model: "", effort: "high" }],
    ["POST", "/conversations", { role: "chat", provider: "codex", model: "opus" }],
  ]);
  for (const p of posts) assert.equal(p.init.headers["X-Sagisawa-Instance"], INST);
});

it("再開は、記録があり、画面から起動できる AI のチャットと統括だけ", () => {
  const over = { ...chat, running: false, resumable: true };
  assert.deepEqual([over, { ...over, role: "supervisor" }].map((c) => resumeBlock(c, [able])), ["", ""]);
  for (const c of [{ ...over, role: "worker" }, { ...over, role: "reviewer" }, { ...over, resumable: false }, { ...over, provider: "codex" }]) assert.notEqual(resumeBlock(c, [able, { ...able, provider: "codex", http: false }]), "");
  for (const x of [null, [], [{ ...able, http: false }]]) assert.notEqual(resumeBlock(over, x), "");
});

it("新しいチャットの AI は、ランタイムが http と答えたときだけ起動できる", () => {
  const all = (http: boolean) => STARTABLE.map((provider) => ({ ...able, provider, http }));
  const can = (x: Parameters<typeof startBlock>[1]) => STARTABLE.filter((p) => startBlock(p, x) === "");
  assert.deepEqual(can(all(true)), ["claude", "codex", "agy"]);
  assert.deepEqual(can([...all(true).slice(0, 2), { ...able, provider: "agy", http: false }]), ["claude", "codex"]);
  assert.deepEqual(can([able]), ["claude"]);
  // まだ読めていない間は、最初に選ばれている Codex だけ
  assert.deepEqual(can(null), ["codex"]);
  assert.deepEqual(can(all(false)), []);
});

it("過去の統括を再開させないのは、表が動いているか交代の途中の間だけで、表自身・チャットと、表が止まったときの復旧は妨げない", () => {
  const sv = { ...chat, role: "supervisor", id: "SV1" };
  const down = sup({ front_id: "SV2" });
  const busy = [{ ...down, front_running: true }, { ...down, handover: { successor_id: "SV3", stage: "preparing" as const } }];
  for (const x of busy) {
    assert.equal(isReplaced(sv, x), true);
    assert.equal(isReplaced({ ...sv, id: "SV2" }, x), false);
    assert.equal(isReplaced(chat, x), false);
  }
  assert.equal(isReplaced(sv, down), false);
});

it("表が替わったら移すのは、前の表を表として開いている間だけで、後任の準備中と文を送っている途中は待つ", () => {
  const calls = ["SV1", "SV2"].map((id) => ({ ...chat, id, role: "supervisor" }));
  const at = (front: string | null, handover: Status["supervisor"]["handover"] = null) => ({ supervisor: { front_id: front, front_running: true, handover } }) as Status;
  const s = { status: at("SV2"), calls, lead: "SV1", onLead: true, sending: {} };
  const sent = (state: Sending["state"]) => ({ SV1: { text: "文", state, base: 1 } });
  assert.equal(nextLead(s), "SV2");
  assert.equal(nextLead({ ...s, status: at("SV1", { successor_id: "SV2", stage: "noting" }) }), null);
  assert.equal(nextLead({ ...s, onLead: false }), null);
  for (const status of [null, at(null)]) assert.equal(nextLead({ ...s, status }), null);
  assert.equal(nextLead({ ...s, calls: calls.slice(0, 1) }), null);
  assert.equal(nextLead({ ...s, sending: sent("sending") }), null);
  for (const state of ["sent", "unknown"] as const) assert.equal(nextLead({ ...s, sending: sent(state) }), "SV2");
});

describe("モデルとエフォート", () => {
  it("受付だけでは変わったことにせず、送った後の結果だけを見る", () => {
    const x = { model: "opus", effort: "", state: "accepted" as const, base: 5 };
    const at = (event: number, ok: boolean, id = "C1") => [{ ...chat, id, settled: { event_id: event, ok } }];
    for (const calls of [[chat], at(5, true), at(6, true, "C2")]) assert.deepEqual(settleChanges({ C1: x }, calls), { C1: x });
    assert.equal(settleChanges({ C1: x }, at(6, true)).C1.state, "done");
    assert.equal(settleChanges({ C1: { ...x, state: "unknown" } }, at(6, false)).C1.state, "failed");
  });
  it("見えている選択と送る値が同じで、開いただけでは何も送らず、使えないエフォートは選択中にしない", () => {
    const [lite, plain] = [{ ...opus, id: "lite", efforts: ["low"], default: "low" }, { ...opus, id: "plain", efforts: [], default: "" }];
    const at = (model: string, effort: string) => (chosen: Partial<Choice>) => {
      const c = { models: [opus, lite, plain], model, effort };
      const pick = pickOf(c, chosen);
      return [pick.model, pick.effort, diffOf(c, pick)];
    };
    const now = at(opus.id, "high");
    assert.deepEqual(now({}), [opus.id, "high", KEEP]);
    assert.deepEqual(now({ effort: "low" }), [opus.id, "low", { model: "", effort: "low" }]);
    assert.deepEqual(now({ model: "lite" }), ["lite", "low", { model: "lite", effort: "low" }]);
    assert.deepEqual(now({ model: "plain", effort: "low" }), ["plain", "", { model: "plain", effort: "" }]);
    // 候補から消えた選択は外し、元のモデルに戻せば何も送らない
    for (const model of ["gone", opus.id]) assert.deepEqual(now({ model }), [opus.id, "high", KEEP]);
    // 分からない今の値は決めつけず、同じエフォートでも、モデルを替えるなら見えている値を送る
    for (const x of [at("", ""), at("", "low"), at(opus.id, ""), at(opus.id, "ultra")]) assert.deepEqual(x({})[2], KEEP);
    assert.deepEqual(at("lite", "low")({ model: opus.id }), [opus.id, "low", { model: opus.id, effort: "low" }]);
  });
});

describe("見る役で断られたら（403）隠す", () => {
  it("会話を外して書きかけは残し、続く別の失敗では表示を戻さない", () => {
    const texts = { drafts: { C1: "書きかけ" }, links: { C1: LINK } };
    const s = { ...texts, error: null, hidden: false, status: { instance: INST, restarting: false, restarting_at: null, supervisor: sup(), partners: [], partners_failure: null, requests: [], user: null }, calls: [chat], tasks: [task("T1")], past: true, messages: [msg(1, "a")], progress: { 1: prog(1, { draft: "途中" }) }, files: [file("f1")], jobs: { 1: job(1, "running") }, details: { 1: detail(1) }, capabilities: [able], heads: { C1: { conversation_id: "C1", model: "opus", effort: "", effective: null, models: null, selection: choices } }, catalog: [], spot: { conversation: "C1", message: 1 }, tries: { 1: 1 } };
    assert.partialDeepStrictEqual(withError(s, new SystemError("", 0)), { hidden: false, calls: [chat] });
    const hidden = withError(s, new SystemError("", 403));
    for (const x of [hidden, withError(hidden, new SystemError("", 0)), withError(hidden, new SystemError("", 502))]) assert.partialDeepStrictEqual(x, { ...texts, hidden: true, status: null, calls: [], tasks: [], past: false, messages: null, progress: {}, files: null, jobs: {}, details: {}, capabilities: null, heads: {}, catalog: null, spot: null, tries: {} });
  });
});

describe("ランタイムの再起動で番号が振り直されても、前の番号で別の会話につながない", () => {
  it("会話の URL は、番号と識別子が両方とも完全に一致するときだけ開く", () => {
    const c = { ...chat, link: LINK };
    const at = placeOf("C1", [c])!;
    assert.deepEqual(at, { id: "C1", link: LINK });
    assert.equal(placeFound(at, [c]), true);
    assert.equal(placeOf("C2", [c]), null);
    // 番号の再利用・識別子の違う番号・欠けた識別子
    for (const calls of [[{ ...c, link: NEXT }], [{ ...c, id: "C2" }], []]) assert.equal(placeFound(at, calls), false);
    for (const link of ["", LINK.slice(0, 31), LINK.toUpperCase()]) assert.equal(placeFound({ id: "C1", link }, [c]), false);
  });
  const OTHER = "ffeeddccbbaa99887766554433221100";
  const lead = { ...chat, id: "SV1", role: "supervisor", link: NEXT };
  const mine = { ...chat, link: LINK };
  const open = { drafts: {}, sending: {} as Record<string, Sending>, later: {}, lead: null as string | null, links: { C1: LINK, SV1: NEXT } as Record<string, string>, picked: null as string | null, onLead: false };
  it("番号と識別子が同じ会話は、開いたまま、下書きと送り方を保つ。受け付けられていた文は、届いたか不明にする", () => {
    const s = { ...open, drafts: { C1: "書きかけ", new: "最初の文" }, sending: { SV1: { text: "受付済み", state: "sent" as const, base: 3, files: ["f1"] }, C1: { text: "途中", state: "sending" as const, base: 1 } }, later: { C1: 4 }, lead: "SV1", picked: "C1" };
    assert.deepEqual(relink(s, [lead, mine], "SV1"), { ...s, sending: { ...s.sending, SV1: { ...s.sending.SV1, state: "unknown" } } });
    const front = { ...open, lead: "SV1", picked: "SV1", onLead: true };
    assert.deepEqual(relink(front, [lead, mine], "SV1"), front);
    for (const picked of ["new", "notices"]) assert.equal(relink({ ...open, picked }, [lead], "SV1").picked, picked);
  });
  it("識別子が違うか、会話が無いなら閉じて、文を送らずに表の下書きへ移す。表がいなければ、最初の統括の下書きにする", () => {
    const s = { ...open, drafts: { C1: "書きかけ", SV1: "表の文" }, sending: { C1: { text: "送った文", state: "sent" as const, base: 1 } }, later: { C1: 4 }, picked: "C1" };
    for (const calls of [[lead, { ...mine, link: OTHER }], [lead]])
      assert.partialDeepStrictEqual(relink(s, calls, "SV1"), { drafts: { SV1: "送った文\n書きかけ\n表の文" }, sending: {}, later: {}, picked: null });
    assert.partialDeepStrictEqual(relink(s, [], null), { drafts: { first: "送った文\n書きかけ\n表の文" }, sending: {}, picked: null });
    // 前の識別子が分からなければ、番号が同じでも確かめられない
    assert.partialDeepStrictEqual(relink({ ...s, links: {} }, [lead, mine], "SV1"), { drafts: { SV1: "送った文\n書きかけ\n表の文" }, picked: null });
    // 表も別の会話なら、前の表とみなさない
    assert.partialDeepStrictEqual(relink({ ...open, drafts: { SV1: "表の文" }, lead: "SV1", picked: "SV1", onLead: true }, [{ ...lead, link: OTHER }], "SV1"), { drafts: { SV1: "表の文" }, lead: null, picked: null, onLead: false });
  });
  it("最初の発言が添付の転送を待っている間に再起動したら、届いたか不明にせず、下書きに戻す。同じ会話でなければ表の下書きへ移す", () => {
    const s = { ...open, drafts: { C1: "次の文" }, sending: { C1: { text: "最初の文", state: "uploading" as const, base: 0 } }, picked: "C1" };
    assert.partialDeepStrictEqual(relink(s, [lead, mine], "SV1"), { drafts: { C1: "最初の文\n次の文" }, sending: {}, picked: "C1" });
    assert.partialDeepStrictEqual(relink(s, [lead, { ...mine, link: OTHER }], "SV1"), { drafts: { SV1: "最初の文\n次の文" }, sending: {}, picked: null });
  });
});

describe("書きかけを読み込み直しても失わない", () => {
  const base = { drafts: {}, sending: {}, later: {}, lead: null, links: { C1: LINK, C2: NEXT, SV1: INST }, picked: null as string | null, onLead: false };
  it("書きかけと開いているものを識別子と組で残し、送信の途中の文は未確認として読む", () => {
    const steer = { text: "追加", state: "sent" as const, base: 1, steer: 4 };
    const s = { ...base, drafts: { C1: "書きかけ" }, sending: { A1: { text: "途中", state: "sending" as const, base: 2 }, A2: { text: "受付済み", state: "sent" as const, base: 0, files: ["f1"] }, A3: steer }, later: { C1: 4 }, lead: "SV1", picked: "C1" };
    const saved = savedOf(s, INST);
    assert.partialDeepStrictEqual(saved, { instance: INST, links: { C1: LINK, SV1: INST }, at: { id: "C1", link: LINK } });
    // 追加指示は、伝える先の発言の番号ごと残す（次の発言として扱わない）
    assert.deepEqual(readSaved(JSON.stringify(saved)), { ...saved, sending: { ...s.sending, A1: { text: "途中", state: "unknown", base: 2 } } });
  });
  it("添付の転送を待っている文は、まだ送っていないので、未確認でなく下書きとして残す", () => {
    const s = { ...base, drafts: { C1: "次の文", C2: "別の文" }, sending: { C1: { text: "最初の文", state: "uploading" as const, base: 0 } } };
    assert.partialDeepStrictEqual(readSaved(JSON.stringify(savedOf(s, INST))), { drafts: { C1: "最初の文\n次の文", C2: "別の文" }, sending: {}, links: { C1: LINK } });
    // 添付だけなら、空の下書きを残さない
    const only = savedOf({ ...base, sending: { C1: { text: "", state: "uploading", base: 0 } } }, INST);
    assert.partialDeepStrictEqual(only, { drafts: {}, sending: {} });
    assert.deepEqual(Object.values(only.drafts).filter(Boolean), []);
  });
  it("表として開いた統括は場所を残さない", () => {
    assert.partialDeepStrictEqual(savedOf({ ...base, picked: "SV1", lead: "SV1", onLead: true }, INST), { at: null, lead: "SV1" });
  });
  it("交代したら書きかけだけを新しい表へ移し、新しい表に書いた文も、前の表に送った文も残す", () => {
    const sending: Record<string, Sending> = { SV1: { text: "未確認の文", state: "unknown", base: 3 } };
    const s = { drafts: { SV1: "書きかけ", C1: "チャットの文" }, sending };
    assert.deepEqual(carryDraft(s, "SV1", "SV2"), { drafts: { SV2: "書きかけ", C1: "チャットの文" }, sending });
    assert.deepEqual(carryDraft({ ...s, drafts: { SV1: "書きかけ", SV2: "先の文" } }, "SV1", "SV2").drafts, { SV2: "書きかけ\n先の文" });
    for (const from of [null, "SV2", "SV3"]) assert.equal(carryDraft(s, from, "SV2"), s);
  });
  it("無い・壊れた値でも止まらない", () => {
    for (const x of [null, "", "{", "1", "null"]) assert.equal(readSaved(x), null);
    const none: Saved = { instance: "", drafts: {}, sending: {}, later: {}, lead: null, links: {}, at: null };
    assert.deepEqual(readSaved('{"instance":1,"drafts":{"C1":1},"sending":{"C1":null},"later":{"C1":"4"},"links":[],"at":"x"}'), none);
  });
});

describe("タスクの段階と報告", () => {
  const report = { supervisor_id: "SV1", text: "終わり", round: 1 };
  it("未配信の警告は、今の担当が受領するか差し戻すまで消さず、次の報告でまた出す", () => {
    const warn = (over: Partial<Task>) => taskState(task("T1", { report, ...over })).warn;
    assert.deepEqual([warn({}), warn({ receiver_id: null }), warn({ receiver_id: "SV1", supervisor_id: "SV2" }), warn({ receiver_id: "SV2", supervisor_id: "SV2" }), warn({ reopened: true })], [true, true, true, false, false]);
    const next = { report: { ...report, round: 2 }, past: [{ report, delivered: false, receiver_id: null }], reopened: false };
    assert.deepEqual([warn(next), warn({ ...next, delivered: true })], [true, false]);
  });
});

describe("操作できる条件", () => {
  const status = { instance: INST, restarting: false, restarting_at: null, supervisor: sup(), partners: [], partners_failure: null, requests: [], user: null };
  const ready = { status, error: null };
  it("再起動待ちの間はできない", () => {
    const x = { ...ready, status: { ...status, restarting: true } };
    assert.deepEqual([canOperate(ready), canOperate(x)], [true, false]);
  });
  it("まだ読めていない間・403 や切断の間は、どれもできない", () => {
    const bad = [{ ...ready, status: null }, { ...ready, error: new SystemError("", 403) }, { ...ready, error: new SystemError("", 0) }];
    for (const x of bad) assert.equal(canOperate(x), false);
  });
});

describe("コマンド", () => {
  it("詳細は、まだ読んでいないものと、読んだ後に終わったものだけを読む", () => {
    const jobs = { 2: job(2, "running"), 4: job(4, "unknown"), 5: job(5, "unknown") };
    const details = { 1: detail(1, { state: "finished", returncode: 0 }), 2: detail(2), 3: detail(3), 5: detail(5) };
    assert.deepEqual(staleJobs([1, 2, 3, 4, 5], jobs, details), [3, 4, 5]);
  });
});

describe("送信と操作の判定", () => {
  it("断られたと言えるのは 4xx とログイン切れだけ（ほかは届いているかもしれないので二重に送らせない）", () => {
    for (const code of [400, 404, 409, 413, 415]) assert.equal(refused(new SystemError("", code)), true);
    assert.equal(refused(new SystemError("", 200, true)), true);
    for (const code of [0, 408, 500, 502, 503, 504]) assert.equal(refused(new SystemError("", code)), false);
  });
  it("届いたかは、送る前より後の同じ文の発言で見る", () => {
    const list = [msg(1, "同じ"), msg(2, "同じ")];
    assert.equal(arrived(list, { text: "同じ", base: 1 }, null), true);
    assert.equal(arrived(list, { text: "同じ", base: 2 }, null), false);
  });
  it("添付のある発言は、送った添付が全部付いた発言だけを届いたものとする", () => {
    const sent = { text: "", base: 1, files: ["f1", "f2"] };
    const list = [msg(1, ""), msg(2, "")];
    assert.equal(arrived(list, sent, [file("f1", { message_ids: [2] }), file("f2")]), false);
    assert.equal(arrived(list, sent, null), false);
    const files = [file("f1", { message_ids: [2] }), file("f2", { message_ids: [1, 2] })];
    assert.equal(arrived(list, sent, files), true);
    assert.deepEqual(filesOf(files, "user", 1).map((f) => f.id), ["f2"]);
  });
  it("過去の発言の再利用は未確認の送信を消さず、復元だけが取り下げる", () => {
    const unknown: Sending = { text: "未確認の文", state: "unknown", base: 3 };
    const s = { drafts: { A1: "書きかけ" }, sending: { A1: unknown } };
    const reused = addDraft(s, "A1", "過去の文");
    assert.deepEqual(reused, { drafts: { A1: "過去の文\n書きかけ" }, sending: { A1: unknown } });
    assert.deepEqual(takeBack(reused, "A1"), { drafts: { A1: "未確認の文\n過去の文\n書きかけ" }, sending: {} });
  });
  it("終了した会話と、ランタイムの中で起動した会話には送れない。AI の違いでは決めない", () => {
    assert.notEqual(readOnlyReason({ ...chat, running: false, writable: false }), "");
    for (const provider of ["claude", "codex", "agy"]) assert.deepEqual([true, false].map((writable) => readOnlyReason({ ...chat, provider, writable }) === ""), [true, false]);
  });
});

it("追加指示の要求は、渡した識別子・会話・発言の番号を持つ", () => {
  const posts = [steerPost(INST, "SV1", 4, "追加")];
  assert.deepEqual(posts.map((p) => [p.init.method, p.path, JSON.parse(p.init.body)]), [
    ["POST", "/conversations/SV1/steer", { message_id: 4, text: "追加" }],
  ]);
  for (const p of posts) assert.equal(p.init.headers["X-Sagisawa-Instance"], INST);
});

describe("返答の経過と返答中の操作", () => {
  const wait = (id: number, over: Partial<Message> = {}) => msg(id, "x", { status: "pending", answer: null, step_count: 0, started_at: AT, ...over });
  it("返答中の発言は、AI に渡していて、経過も読めている先頭の 1 件だけ", () => {
    const live = { 2: prog(2, { status: "pending" }) };
    assert.equal(replying([msg(1, "a"), wait(2), wait(3, { started_at: null })], live), 2);
    for (const [list, p] of [[[wait(2)], {}], [[wait(2)], { 2: prog(2) }], [[wait(2, { started_at: null })], live], [[msg(2, "a")], live], [null, live]] as const) assert.equal(replying(list, p), null);
  });
  it("追加指示が届いたかは、その発言の経過に、送る前より後の同じ文があるかで見る", () => {
    const p = { 4: prog(4, { steps: [step(1, { kind: "steer", text: "追加" }), step(2, { text: "追加" })] }) };
    assert.equal(steered(p, { text: "追加", base: 0, steer: 4 }), true);
    for (const sent of [{ text: "追加", base: 1, steer: 4 }, { text: "別", base: 0, steer: 4 }, { text: "追加", base: 0, steer: 5 }, { text: "追加", base: 0 }]) assert.equal(steered(p, sent), false);
  });
  it("返答中の発言は今の返答へ伝え、状態が分かるまで送らず、対応なし・添付・選択のときだけ次の発言にする", () => {
    const live = { 4: prog(4, { status: "pending" }) };
    assert.deepEqual(sendWay([wait(4)], live, true, false, undefined), { to: "steer", message: 4 });
    // 前の返答で選んだ送り方は、次の返答では効かない
    assert.deepEqual(sendWay([wait(4)], live, true, false, 3), { to: "steer", message: 4 });
    for (const x of [sendWay(null, live, true, false, undefined), sendWay([wait(4)], {}, true, false, undefined), sendWay([wait(4)], live, null, false, undefined)]) assert.deepEqual(x, { to: "wait" });
    for (const x of [sendWay([wait(4)], live, false, false, undefined), sendWay([wait(4)], live, true, true, undefined), sendWay([wait(4)], live, true, false, 4), sendWay([msg(4, "a")], {}, true, false, undefined)]) assert.deepEqual(x, { to: "next" });
  });
});

describe("タブの外で知らせる異常", () => {
  const sv = { ...chat, id: "SV1", role: "supervisor" };
  const status = { instance: INST, restarting: false, supervisor: { front_id: "SV1", front_running: true }, partners: [], requests: [] } as unknown as Status;
  const base = { status, calls: [sv, chat], tasks: [] as Task[], error: null as SystemError | null, hidden: false };
  const failed = { ...sv, bad: "failed" as const };
  const report = { text: "秘密の報告" } as unknown as Task["report"];
  it("チャットや名無しの失敗・終了した会話・完了したタスクは異常に含めない", () => {
    assert.deepEqual(alertsOf(base), []);
    assert.deepEqual(alertsOf({ ...base, calls: [sv, { ...chat, bad: "failed" }] }), []);
    assert.deepEqual(alertsOf({ ...base, calls: [sv, { ...chat, id: "AN1", role: "anonymous", bad: "failed" }] }), []);
    assert.deepEqual(alertsOf({ ...base, calls: [{ ...failed, running: false }], tasks: [task("T1", { report, completed: true })] }), []);
    assert.deepEqual(alertsOf({ ...base, calls: [{ ...chat, role: "worker", running: false, ending: "failed" }] }), []);
    const all = alertsOf({ ...base, status: { ...status, supervisor: { ...status.supervisor, front_running: false, handover_failed: true } }, calls: [failed, chat], tasks: [task("T1", { report })] });
    assert.deepEqual(all.map((a) => a.kind).sort(), ["call", "front", "handover", "task"]);
  });
  it("403・切断・まだ読めていない間は知らせず、印に依頼や報告の本文を入れない", () => {
    const now = { ...base, tasks: [task("T1", { request: "秘密の依頼", report })] };
    assert.equal(knownAlerts(now)?.length, 1);
    assert.ok(!JSON.stringify([knownAlerts(now), alertMark(now)]).includes("秘密"));
    for (const s of [{ ...now, error: new SystemError("切れた", 0) }, { ...now, error: new SystemError("停止中", 503) }, { ...now, hidden: true }, { ...now, status: null }]) assert.deepEqual([knownAlerts(s), alertMark(s)], [null, null]);
  });
});

describe("ユーザーの対応待ちと、システムの異常・未処理", () => {
  const sv = { ...chat, id: "SV1", role: "supervisor" };
  const status = { instance: INST, restarting: false, supervisor: { front_id: "SV1", front_running: true }, partners: [], requests: [] } as unknown as Status;
  const base = { status, calls: [sv, chat], tasks: [] as Task[], jobs: {} as Jobs, error: null as SystemError | null, hidden: false };
  const report = { text: "報告" } as unknown as Task["report"];
  const bad = "failed" as const;
  it("記録に根拠のあるものだけを分け、異常と未配信は印と同じ判定にし、動いているものや終わったものを未処理と決めつけない", () => {
    const tasks = [
      task("T1", { report }),
      task("T2", { work: work("waiting", { question: "承認?" }) }),
      task("T3", { work: work("waiting") }),
      task("T4", { work: work("waiting") }),
      task("T5", { work: work("waiting"), progress: { current: 1, total: 2, description: "" } }),
      task("T6"),
      task("T7", { completed: true, report, work: work("done", { question: "済" }) }),
      task("T8", { report, delivered: true, work: work("working") }),
      task("T9", { work: work("waiting", { question: "どちら?", question_target: "user" }) }),
    ];
    const worker = { ...chat, id: "A1", task_id: "T4", role: "worker" };
    const s = { ...base, calls: [{ ...sv, bad }, { ...chat, bad }, worker], tasks };
    const x = noticesOf(s)!;
    const ids = (list: readonly Task[]) => list.map((t) => t.id);
    assert.deepEqual([x.alerts.map((a) => [a.kind, a.id]), x.chats.map((a) => [a.kind, a.id]), ids(x.questions), ids(x.reports), ids(x.unstarted), x.count], [[["call", "SV1"]], [["call", "C1"]], ["T2"], ["T1"], ["T3"], 5]);
    assert.equal(x.alerts.length + x.reports.length, alertsOf(s).length);
    // 対応待ちに出るのはユーザー宛ての質問だけ
    assert.deepEqual([ids(turnsOf(s).tasks), turnsOf(s).count], [["T9"], 1]);
    // チャットは一覧にだけ出し、つまみ・上の帯・題名では知らせない。返答中・終了・アーカイブしたものは数えない
    const asked = (over: Partial<Call>) => ({ ...base, calls: [sv, { ...chat, ...over }] });
    const lost = asked({ bad: "unknown" });
    assert.deepEqual([noticesOf(lost)?.count, alertsOf(lost), alertMark(lost)], [1, [], ""]);
    // 名無しの失敗は、作ったプログラムが扱う
    for (const running of [true, false]) assert.partialDeepStrictEqual(noticesOf({ ...base, calls: [sv, { ...chat, id: "AN1", role: "anonymous", running, bad, left: { count: 1, first: msg(1, "a", { status: "failed" }) } }] }), { count: 0, unsure: 0 });
    const three = { ...base, calls: [sv, { ...chat, bad }, { ...chat, bad, id: "C2", archived: true }, { ...chat, bad, id: "C10" }] };
    const order = three.calls.map((c) => c.id);
    const notices = noticesOf(three)!;
    assert.deepEqual(notices.chats.map((a) => a.id).sort(), ["C1", "C10"]);
    assert.equal(notices.count, 2);
    assert.deepEqual(three.calls.map((c) => c.id), order);
    for (const s of [asked({ waiting_message_ids: [2], bad }), asked({ bad, running: false }), asked({})]) assert.partialDeepStrictEqual(noticesOf(s), { count: 0 });
  });
  it("開始待ちの依頼は、依存先が進んでいる間は数えず、依存先が取りやめになったら数える", () => {
    const list = (stage: string) => noticesOf({ ...base, tasks: [task("T1", { completed: stage === "cancelled", work: work(stage) }), task("T2", { work: work("waiting", { after_task_ids: ["T1"] }) })] })!.unstarted.map((t) => t.id);
    assert.deepEqual([list("working"), list("cancelled"), list("done")], [[], ["T2"], ["T2"]]);
  });
  it("結果不明のコマンドだけを数える", () => {
    const notices = noticesOf({ ...base, jobs: { 1: job(1, "unknown"), 2: job(2, "running"), 3: job(3, "unknown") } })!;
    assert.deepEqual([...notices.lost].sort(), [1, 3]);
    assert.equal(notices.count, 2);
  });
  it("同じタスク・同じ役割の会話が後から起動か再開していれば、古いワーカーの発言を未処理と断定しない", () => {
    const w = (id: string, started: number, over: Partial<Call> = {}): Call => ({ ...chat, id, task_id: "T1", role: "worker", running: false, started_event_id: started, left: { count: 1, first: msg(1, "a", { status: "failed" }) }, ...over });
    const see = (...calls: Call[]) => {
      const x = noticesOf({ ...base, calls, tasks: [task("T1", { work: work("working") })] })!;
      return [x.ended.map((e) => e.call.id), x.unsure];
    };
    const live = { running: true, left: null };
    assert.deepEqual(see(w("A1", 1), w("A2", 5, live)), [[], 1]);
    // 先に起動して並行している会話は後任とみなさず、古い番号でも再開した方を後とみなす
    assert.deepEqual(see(w("A1", 1, live), w("A2", 5)), [["A2"], 0]);
    assert.deepEqual(see(w("A1", 9), w("A2", 5, live)), [["A1"], 0]);
    assert.deepEqual(see(w("A1", 1), w("A2", 5)), [["A2"], 1]);
    // 役割かタスクが違えば別の仕事
    for (const over of [{ role: "reviewer" }, { task_id: "T2" }]) assert.deepEqual(see(w("A1", 1), w("A2", 5, { ...live, ...over })), [["A1"], 0]);
  });
  it("発言の残る終了した会話のうち、片付いた会話と交代した統括は数えない", () => {
    const first = { id: 3, status: "failed" as const, reason: "closed", resets_at: null, received_at: AT, started_at: null };
    const count = (call: Partial<Call>, tasks: Task[] = [], front = "SV1") => noticesOf({ ...base, status: { ...status, supervisor: { ...status.supervisor, front_id: front } }, calls: [{ ...chat, running: false, left: { count: 2, first }, ...call }], tasks })!.ended.length;
    assert.deepEqual([count({}), count({ left: null }), count({ archived: true }), count({ running: true }), count({ waiting_message_ids: [4] })], [1, 0, 0, 0, 0]);
    assert.deepEqual([count({ role: "supervisor" }), count({ role: "supervisor" }, [], "C1")], [0, 1]);
    assert.deepEqual([count({ role: "worker", task_id: "T1" }, [task("T1")]), count({ role: "worker", task_id: "T1" }, [task("T1", { completed: true })])], [1, 0]);
  });
  it("判断待ちの宛先は記録の値だけで決め、null と知らない値は不明、質問が無いか終わったタスクは宛先が残っていても出さない", () => {
    const of = (over: Partial<Work>, o: Partial<Task> = {}) => questionTarget(task("T1", { work: work("working", over), ...o }));
    assert.deepEqual(["user", "supervisor", null, "", "SV1", "User"].map((question_target) => of({ question: "承認?", question_target })), ["user", "supervisor", "unknown", "unknown", "unknown", "unknown"]);
    assert.deepEqual([of({}), of({ question: "", question_target: "user" }), of({ question: " ", question_target: "user" }), of({ question: "承認?", question_target: "user" }, { completed: true })], [null, null, null, null]);
  });
  it("403・切断・まだ読めていない間は、無いとも有るとも言わない", () => {
    const now = { ...base, tasks: [task("T1", { report })] };
    for (const s of [{ ...now, error: new SystemError("切れた", 0) }, { ...now, error: new SystemError("停止中", 503) }, { ...now, hidden: true }, { ...now, status: null }]) assert.equal(noticesOf(s), null);
    assert.equal(noticesOf(base)?.count, 0);
  });
});

describe("チャットの休止と復帰", () => {
  const calls = [{ ...chat, writable: true, activity: "awake" as const }, { ...chat, id: "C2", running: false, writable: false, activity: null, ending: "stopped" as const }];
  it("休止中と復帰中は書き込めるが、終了後は書き込めない", () => {
    for (const activity of ["asleep", "waking", "awake"] as const) {
      assert.equal(readOnlyReason({ ...calls[0], activity }), "");
    }
    assert.notEqual(readOnlyReason(calls[1]), "");
  });
});

it("アーカイブの要求は渡した識別子を持つ", () => {
  const posts = [archivePut(INST, "C1", true), archivePut(INST, "C1", false)];
  assert.deepEqual(posts.map((p) => [p.init.method, p.path, JSON.parse(p.init.body)]), [
    ["PUT", "/conversations/C1/archive", { archived: true }],
    ["PUT", "/conversations/C1/archive", { archived: false }],
  ]);
  for (const p of posts) assert.deepEqual(p.init.headers, { "Content-Type": "application/json", "X-Sagisawa-Instance": INST });
});

describe("チャットのアーカイブ", () => {
  it("アーカイブできるのは、内部で起動したと分かっていないチャットだけ", () => {
    for (const x of [chat, { ...chat, running: false, writable: false }]) assert.equal(archivable(x), true);
    for (const x of [{ ...chat, role: "supervisor" }, { ...chat, writable: false }]) assert.equal(archivable(x), false);
  });
});
