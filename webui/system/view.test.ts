import assert from "node:assert/strict";
import { it } from "node:test";
import type { Call, Task } from "../core/api.ts";
import { looseRows, mixCalls, taskRows } from "./view.ts";

const call = (id: string, task_id: string, o: Partial<Call> = {}): Call => ({ id, task_id, partner_id: null, role: "worker", provider: "claude", running: false, message_count: 1, resumable: false, model: "", effort: "", writable: !!o.running, updated_at: null, link: id, archived: false, title: null, ending: "failed", activity: o.running ? "awake" : null, waiting_message_ids: [], bad: null, left: null, active_at: null, changed_event_id: 1, started_event_id: 1, settled: null, task: null, ...o });
const task = (number: string, stage: string, completed = false): Task => ({ id: number, request: "依頼", short: null, supervisor_id: "SV1", completed, delivered: false, progress: null, report: null, work: { stage, question: "", question_target: null, places: [], after_task_ids: [], branch: "" }, receiver_id: null, reopened: false, past: [], wanted: false, active_at: null });

it("失敗したワーカーは、進めているタスクで代わりが始まるまで残し、待ち・終わったタスクでは出さない", () => {
  const input = (calls: Call[], tasks: Task[]) => ({ calls: calls.map((c) => ({ ...c, task: tasks.some((t) => t.id === c.task_id) ? { title: "依頼", supervisor_id: "SV1" } : c.task })), tasks, busy: {}, now: 0, user: "" });
  const shown = (calls: Call[], tasks: Task[]) => [taskRows(input(calls, tasks)).flatMap((r) => (r.only ? [r.only] : r.workers)), looseRows(input(calls, tasks))].map((xs) => xs.map((w) => w.call.id));
  assert.deepEqual(shown([call("A1", "T1")], [task("T1", "working")]), [["A1"], []]);
  assert.deepEqual(shown([call("A1", "T1"), call("A2", "T1", { running: true, ending: null })], [task("T1", "working")]), [["A2"], []]);
  assert.deepEqual(shown([call("A1", "T1")], [task("T1", "waiting")]), [[], []]);
  assert.deepEqual(shown([call("A1", "T1")], [task("T1", "done", true)]), [[], []]);
  // 完了したタスクは一覧に無いことがあるので、会話の task で見分ける
  assert.deepEqual(shown([call("A1", "T1", { task: { title: "依頼", supervisor_id: "SV1" } })], []), [[], []]);
  assert.deepEqual(shown([call("A1", "T1")], []), [[], ["A1"]]);
  assert.deepEqual(shown([call("A1", "T1", { ending: null })], []), [[], []]);
});

// 同じ番号の会話が複数のホストにあるとき、行を押して別のホストの会話を開き、そこへ送ることを防ぐ
it("全部のホストの会話を混ぜても、同じ番号の会話はそれぞれのホストと組のまま", () => {
  const host = (name: string, at: string) => ({ name, sys: { state: { calls: [call("C1", "C1", { role: "chat", title: name, updated_at: at })] } } });
  const rows = mixCalls([host("", "2026-12-29T01:00:00Z"), host("desktop-pc", "2026-12-29T02:00:00Z")], () => true);
  assert.deepEqual(rows.map((x) => x.host.name).sort(), ["", "desktop-pc"]);
  for (const row of rows) assert.equal(row.call.title, row.host.name);
});
