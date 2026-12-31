/** 操作できるホストの一覧と、接続の状態（api/peers）。登録がなければこのホストだけ */
import { SystemError, getPeers, type Peer, type Peers } from "./api.ts";
import { hhmm } from "./format.ts";

const READ_MS = 5000;
/** 読めないときに、次に読むまで */
const DOWN_MS = 15_000;

/** 切れているときに出す短い文（つながっていれば ""） */
export function cutWord(peer: Peer | null): string {
  if (!peer || peer.connected) return "";
  if (peer.off) return peer.off === "self" ? "接続を停止中" : "相手が接続を停止中";
  const since = hhmm(peer.disconnected_at);
  return `切断中${since && `・${since} から`}`;
}

/** own はこのホストの名前、list の null はまだ読めていない、failed は最後に読めなかったか */
export type Hosts = { own: string; list: readonly Peer[] | null; failed: boolean };

/** changed は、一覧が変わるたびに呼ぶ。相手がなければ、見せ始めたときに 1 回読むだけにする。隠れている間は、見張るホストを知るために、読めるまで読んで止める */
export function createHosts(changed: () => void) {
  let body: Peers | null = null;
  let view: Hosts = { own: "このホスト", list: null, failed: false };
  let mode: "shown" | "hidden" | null = null;
  let stop = () => {};
  const set = (got: Peers | null, failed: boolean) => {
    if (failed === view.failed && (!got || JSON.stringify(got) === JSON.stringify(body))) return;
    body = got ?? body;
    view = { own: body?.name ?? "このホスト", list: body?.peers ?? null, failed };
    changed();
  };
  const poll = () => {
    const own = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const read = async () => {
      let wait = READ_MS;
      try {
        const got = await getPeers(own.signal);
        if (own.signal.aborted) return;
        // ランタイムが答えられないとき、窓口は名前の無い空の一覧を返す。前に相手がいたなら、登録が消えたのではなく読めなかったとみなす（画面と転送中の添付を残す）。隠れている間は、復旧後に相手を見張れるように、いつも読めなかったとみなす
        if (!got.name && (mode === "hidden" || body?.peers.length)) throw new SystemError("一覧を読めない", 503);
        set(got, false);
        if (!got.peers.length || mode !== "shown") return;
      } catch {
        if (own.signal.aborted) return;
        wait = DOWN_MS;
        set(null, true);
      }
      timer = setTimeout(read, wait);
    };
    void read();
    return () => {
      own.abort();
      clearTimeout(timer);
    };
  };
  const look = () => {
    stop();
    stop = !document.hidden && (mode === "shown" || (mode === "hidden" && !body?.name)) ? poll() : () => {};
  };
  return {
    view: () => view,
    /** 一覧を使う画面を、見せている（shown）・置いて隠している（hidden）・置いていない（null） */
    setMode: (next: typeof mode) => {
      if (next === mode) return;
      mode = next;
      if (mode) document.addEventListener("visibilitychange", look);
      else document.removeEventListener("visibilitychange", look);
      look();
    },
  };
}
