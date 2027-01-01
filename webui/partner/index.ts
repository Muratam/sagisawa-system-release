/** partner.js で公開する、画面を持たないパートナーの会話。取得・送信・下書き・添付は、鷺沢システムの画面と同じ core/session.ts が行い、ここでは外に見せる形にするだけ */
import { fitsFileLimit, sendState } from "../core/attach.ts";
import { feedOf } from "../core/feed.ts";
import { canOperate, partnerOf, placeOf, readOnlyReason, replying, sendWay } from "../core/model.ts";
import { createSession, type System } from "../core/session.ts";
import { lastReply, type Last } from "./reply.ts";
import type { Partner, PartnerAttachment, PartnerModule, PartnerState } from "./public.ts";

export type * from "./public.ts";

type State = System["state"];

function connectionOf({ error, hidden, status, cut }: State): PartnerState["connection"] {
  if (hidden) return "forbidden";
  if (!error) return status ? "online" : "connecting";
  return error.relogin ? "signed-out" : status && !cut ? "retrying" : "offline";
}

/** 外に見せる値と、操作に使う内部の値 */
function look(id: string, sys: System, last: Last | null) {
  const { state } = sys;
  const { status, messages, progress, capabilities } = state;
  const call = state.calls.find((c) => c.id === state.picked) ?? null;
  const at = call?.id ?? "";
  const partner = call ? partnerOf(call, status) : status?.partners.find((p) => p.id === id);
  const writable = !!call && !readOnlyReason(call);
  const conversation: PartnerState["conversation"] = !status ? "unknown" : partner?.failure ? "failed" : call ? (call.running ? "ready" : "stopped") : partner ? "preparing" : "missing";

  // 交代の前の会話に送って、まだ届いたと分からない発言も出す
  const held = state.sending[at] ? at : (Object.keys(state.sending).find((x) => state.sending[x].state !== "sent") ?? "");
  const sent = call ? state.sending[held] : undefined;
  const busy = !!state.sending[at];
  // 送っている発言の添付は、断られて戻るまで出さない
  const items = busy ? [] : sys.attached.filter((x) => x.to === at);
  const attachments = items.map((x): PartnerAttachment => ({ id: x.k, name: x.name, preview: x.url, percent: x.percent, ready: !!x.id, error: !x.err ? null : fitsFileLimit(x.size) ? "failed" : "too-large" }));

  const draft = state.drafts[at] ?? "";
  const operable = canOperate(state);
  const now = replying(messages, progress);
  const steerable = capabilities ? !!capabilities.find((c) => c.provider === call?.provider && c.http)?.steer : null;
  const way = sendWay(messages, progress, steerable, items.length > 0, state.later[at]);
  const block: PartnerState["block"] =
    !status || state.error ? "offline"
    : !operable ? "restarting"
    : !writable ? "closed"
    : busy ? "sending"
    : items.some((x) => !x.id && !x.err) ? "uploading"
    : way.to === "wait" ? "loading"
    : items.some((x) => x.err) ? "attachment"
    : sendState(draft, items).ok ? null : "empty";

  const { toast } = sys;
  const shown: PartnerState = {
    connection: connectionOf(state),
    conversation,
    target: { host: "", conversation: call ? placeOf(at, state.calls) : null },
    loaded: !!messages,
    working: !!call?.running && call.waiting_message_ids.length > 0,
    reply: last?.reply ?? null,
    outgoing: sent && sent.state !== "uploading" ? { text: sent.text, state: sent.state } : null,
    restorable: sent?.state === "unknown" ? "outgoing" : writable && last?.lost ? "reply" : null,
    writable,
    draft,
    attachable: writable && operable && !busy && state.files !== null,
    attachments,
    lostAttachments: state.missing[at] ?? [],
    later: now !== null && steerable && writable && !busy ? { on: way.to === "next", fixed: items.length > 0 } : null,
    block,
    notice: toast && toast.kind !== "other" ? { id: toast.n, kind: toast.kind } : null,
  };
  return { shown, at, held, now };
}

export const createPartner: PartnerModule["createPartner"] = (id): Partner => {
  const session = createSession(feedOf(""), { partner: id });
  const listeners = new Set<() => void>();
  let read: Pick<State, "messages" | "progress" | "calls"> | null = null;
  let last: Last | null = null;
  const view = () => {
    const sys = session.view();
    const { messages, progress, calls } = sys.state;
    // 打鍵のたびに、返答の全文を読み直さない
    if (messages !== read?.messages || progress !== read.progress || calls !== read.calls) {
      read = { messages, progress, calls };
      last = messages && lastReply(messages, progress, calls);
    }
    return look(id, sys, last);
  };
  let now = view();
  session.subscribe(() => {
    const next = view();
    const same = JSON.stringify(next.shown) === JSON.stringify(now.shown);
    now = same ? { ...next, shown: now.shown } : next;
    if (!same) for (const run of [...listeners]) run();
  });
  session.setLevel("open");

  let disposed = false;
  return {
    get state() {
      return now.shown;
    },
    subscribe: (listener) => {
      listeners.add(listener);
      return () => void listeners.delete(listener);
    },
    setActive: (active) => {
      if (!disposed) session.setLevel(active ? "open" : "watch");
    },
    refresh: () => {
      if (!disposed) void session.view().sync();
    },
    dispose: () => {
      disposed = true;
      listeners.clear();
      session.dispose();
    },
    setDraft: (text) => {
      if (now.shown.writable) session.view().setDraft(now.at, () => text);
    },
    send: () => {
      if (!disposed && !now.shown.block) void session.view().send(now.at);
    },
    setLater: (on) => {
      if (now.shown.later) session.view().setLater(now.at, on ? now.now : null);
    },
    restore: () => {
      const { reuse, restore } = session.view();
      if (now.shown.restorable === "outgoing") restore(now.held);
      else if (now.shown.restorable && last) reuse(now.at, last.lost);
    },
    attach: (files) => {
      if (!disposed && now.shown.attachable) session.view().attach(files, now.at);
    },
    detach: (item) => session.view().detach(item, now.at),
  };
};
