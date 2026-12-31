/**
 * 配信の音を鳴らす。video の音量は iPhone では変えられないので、Web Audio で鳴らす。
 * 音量（level）と一時的な倍率（gain）は別の段で掛ける。どちらを変えても、もう一方の変化の途中を乱さない。
 */
export type Speaker = {
  /** 自動再生の制限か、ほかの音の割り込みで止まっている */
  readonly blocked: boolean;
  play(track: MediaStreamTrack | undefined): void;
  setLevel(level: number): void;
  fade(gain: number, ms: number): void;
  setSink(id: string): void;
  /** ページが操作されたときに呼ぶ。止まっていれば鳴らし始める */
  resume(): void;
  close(): void;
};

/** 音量を一度に変えると雑音が出るので、短くつなぐ */
const STEP_MS = 20;

/** changed は、blocked が変わり得るときに呼ぶ */
export function createSpeaker(changed: () => void): Speaker {
  const context = new AudioContext();
  const level = context.createGain();
  const gain = context.createGain();
  level.connect(gain).connect(context.destination);
  let source: MediaStreamAudioSourceNode | undefined;
  let playing: MediaStreamTrack | undefined;
  const move = ({ gain: param }: GainNode, value: number, ms: number) => {
    const now = context.currentTime;
    const from = param.value;
    param.cancelScheduledValues(now);
    param.setValueAtTime(from, now);
    param.linearRampToValueAtTime(value, now + Math.max(ms, STEP_MS) / 1000);
  };
  const resume = () => {
    if (context.state !== "running" && context.state !== "closed") context.resume().catch(() => {});
  };
  context.addEventListener("statechange", changed);
  resume();
  return {
    get blocked() {
      return context.state !== "running";
    },
    play: (track) => {
      if (track === playing) return;
      source?.disconnect();
      playing = track;
      source = track && context.createMediaStreamSource(new MediaStream([track]));
      source?.connect(level);
    },
    setLevel: (value) => move(level, value, 0),
    fade: (value, ms) => move(gain, value, ms),
    setSink: (id) => {
      // 型にまだない。Safari にはない
      (context as AudioContext & { setSinkId?: (id: string) => Promise<void> }).setSinkId?.(id).catch(() => {});
    },
    resume,
    close: () => {
      context.removeEventListener("statechange", changed);
      source?.disconnect();
      void context.close();
    },
  };
}
