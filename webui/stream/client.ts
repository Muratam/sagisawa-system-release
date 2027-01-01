/** 配信の視聴の接続。画面を持たず、MediaStream だけを渡す。切れたら自分でつなぎ直す */
import { asError, connectStream, getPeers, getStatus } from "../core/api.ts";
import type { StreamConnection, StreamError, StreamModule, StreamOptions, StreamStatus } from "./public.ts";

const RETRY_MS = 1000;
const RETRY_MAX_MS = 30_000;
/** 配信がない間に、作られたかを確かめる間隔 */
const MISSING_MS = 5000;
/** 経路の候補を集める時間。過ぎたら、集まった分だけで進める */
const GATHER_MS = 3000;
/** 応答を受け取ってから、映像の経路が通るまで */
const OPEN_MS = 15_000;
/** 一時的な途切れとみなして、戻るのを待つ時間 */
const LOST_MS = 5000;
/** これより長く続いた視聴が切れたら、間を空けずにつなぎ直す。つながってもすぐ切れる相手には、間隔を延ばしていく */
const STEADY_MS = 10_000;

/** 相手とは話せたが、映像の経路が通らない */
class Unreachable extends Error {}

/** 暗号化した通信路。max-bundle なので、映像と音声で同じもの */
const transportOf = (pc: RTCPeerConnection) => pc.getReceivers()[0]?.transport;

/** pc の様子が変わるたびに done を確かめ、真になったら解決する。ms を過ぎれば false。中断されれば失敗する */
function until(pc: RTCPeerConnection, done: () => boolean, ms: number, signal: AbortSignal): Promise<boolean> {
  return new Promise((resolve, reject) => {
    const own = new AbortController();
    const end = (settle: () => void) => {
      clearTimeout(timer);
      own.abort();
      settle();
    };
    const look = () => done() && end(() => resolve(true));
    const timer = setTimeout(() => end(() => resolve(false)), ms);
    for (const type of ["icegatheringstatechange", "connectionstatechange"]) pc.addEventListener(type, look, { signal: own.signal });
    transportOf(pc)?.addEventListener("statechange", look, { signal: own.signal });
    signal.addEventListener("abort", () => end(() => reject(signal.reason)), { signal: own.signal });
    if (signal.aborted) end(() => reject(signal.reason));
    else look();
  });
}

/** 間を空ける。画面が見えるようになるか、回線が戻れば、すぐに終わる */
function pause(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const own = new AbortController();
    const end = () => {
      clearTimeout(timer);
      own.abort();
      resolve();
    };
    const timer = setTimeout(end, ms);
    window.addEventListener("online", end, { signal: own.signal });
    document.addEventListener("visibilitychange", () => document.hidden || end(), { signal: own.signal });
    signal.addEventListener("abort", end, { signal: own.signal });
    if (signal.aborted) end();
  });
}

/** 1 回つなぐ。起動識別子は毎回読むので、管理ホストが再起動していても続けられる */
async function dial({ name, host }: StreamOptions, signal: AbortSignal): Promise<RTCPeerConnection> {
  const { instance } = await getStatus(host && host !== (await getPeers(signal)).name ? host : "");
  const { ice_servers: ice } = await connectStream(instance, name, null, signal);
  signal.throwIfAborted();
  const pc = new RTCPeerConnection({ iceServers: ice, bundlePolicy: "max-bundle" });
  try {
    for (const kind of ["video", "audio"]) pc.addTransceiver(kind, { direction: "recvonly" });
    await pc.setLocalDescription();
    await until(pc, () => pc.iceGatheringState === "complete", GATHER_MS, signal);
    const { answer } = await connectStream(instance, name, pc.localDescription!.sdp, signal);
    await pc.setRemoteDescription({ type: "answer", sdp: answer! });
    await until(pc, () => pc.connectionState === "connected" || pc.connectionState === "failed", OPEN_MS, signal);
    if (pc.connectionState !== "connected") throw new Unreachable("時間内に映像の接続を確立できませんでした");
    return pc;
  } catch (e) {
    pc.close();
    throw e;
  }
}

/** 切れるまで待つ。相手が閉じた合図は通信路にすぐ出るが、pc の状態は数秒遅れて変わる。合図のない相手は、pc の状態で分かる */
async function lost(pc: RTCPeerConnection, signal: AbortSignal): Promise<void> {
  const up = () => pc.connectionState === "connected";
  const dead = () => [pc.connectionState, transportOf(pc)?.state].some((state) => state === "failed" || state === "closed");
  while (!dead()) {
    await until(pc, () => !up() || dead(), 2 ** 31 - 1, signal);
    if (!(await until(pc, () => up() || dead(), LOST_MS, signal))) return;
  }
}

function statusOf(e: unknown): StreamStatus {
  if (e instanceof Unreachable) return "failed";
  const { status, relogin } = asError(e);
  if (relogin) return "signed-out";
  if (status === 404) return "missing";
  // 409 は起動識別子の不一致か再起動待ち、424 は別のホストとの切断
  return status >= 400 && status < 500 && status !== 409 && status !== 424 ? "failed" : "reconnecting";
}

/** すぐに返し、つながらなくても試し続ける */
export function createConnection(options: StreamOptions): StreamConnection {
  const mediaStream = new MediaStream();
  const listeners = new Set<() => void>();
  const own = new AbortController();
  let status: StreamStatus = "connecting";
  const set = (next: StreamStatus) => {
    if (next === status || status === "closed") return;
    status = next;
    for (const listener of [...listeners]) listener();
  };
  const run = async () => {
    let wait = RETRY_MS;
    let last: RTCPeerConnection | undefined;
    while (!own.signal.aborted) {
      try {
        const pc = await dial(options, own.signal);
        const since = performance.now();
        const old = mediaStream.getTracks();
        for (const { receiver } of pc.getTransceivers()) mediaStream.addTrack(receiver.track);
        for (const track of old) mediaStream.removeTrack(track);
        // 切れてもここまで閉じない。先に閉じるとトラックが全部終わり、映している video が黒くなって止まる
        last?.close();
        last = pc;
        set("playing");
        await lost(pc, own.signal);
        if (performance.now() - since >= STEADY_MS) wait = 0;
        set("reconnecting");
      } catch (e) {
        if (!own.signal.aborted) set(statusOf(e));
      }
      await pause(status === "missing" ? MISSING_MS : wait, own.signal);
      wait = status === "missing" ? RETRY_MS : Math.min(Math.max(wait * 2, RETRY_MS), RETRY_MAX_MS);
    }
    last?.close();
  };
  const close = () => {
    own.abort();
    set("closed");
    options.signal?.removeEventListener("abort", close);
  };
  options.signal?.addEventListener("abort", close);
  if (options.signal?.aborted) close();
  void run();
  return {
    mediaStream,
    get status() {
      return status;
    },
    subscribe: (listener) => {
      listeners.add(listener);
      return () => void listeners.delete(listener);
    },
    close,
  };
}

class OpenError extends Error implements StreamError {
  readonly code: StreamError["code"];
  constructor(code: StreamError["code"]) {
    super(`配信に接続できませんでした（${code}）`);
    this.name = "StreamError";
    this.code = code;
  }
}

export const openStream: StreamModule["openStream"] = (options) => {
  const connection = createConnection(options);
  return new Promise((resolve, reject) => {
    const look = () => {
      const { status } = connection;
      if (status === "connecting") return;
      stop();
      if (status === "playing") return resolve(connection);
      connection.close();
      reject(status === "closed" ? options.signal?.reason : new OpenError(status === "missing" || status === "signed-out" ? status : "failed"));
    };
    const stop = connection.subscribe(look);
    look();
  });
};
