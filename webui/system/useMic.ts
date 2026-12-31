/** 音声入力（ブラウザの SpeechRecognition） */
import { useCallback, useEffect, useRef, useState } from "react";

type Rec = {
  lang: string;
  continuous: boolean;
  interimResults: boolean;
  onresult: ((ev: { resultIndex: number; results: ArrayLike<{ isFinal: boolean; 0: { transcript: string } }> }) => void) | null;
  onerror: ((ev: { error: string }) => void) | null;
  onend: (() => void) | null;
  start(): void;
  stop(): void;
};
type RecCtor = new () => Rec;

function recognizer(): RecCtor | null {
  const w = window as unknown as { SpeechRecognition?: RecCtor; webkitSpeechRecognition?: RecCtor };
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null;
}

/** 音声認識が使えるか（認識の無いブラウザ・マイクを許していないページではボタンを出さない） */
function micSupported(): boolean {
  if (!recognizer()) return false;
  const d = document as unknown as { permissionsPolicy?: { allowsFeature(f: string): boolean }; featurePolicy?: { allowsFeature(f: string): boolean } };
  const pol = d.permissionsPolicy ?? d.featurePolicy;
  try {
    return !pol || pol.allowsFeature("microphone");
  } catch {
    return true;
  }
}

/**
 * ja-JP で聞き取る。押して開始・もう一度押して終了（黙って認識が切れても、止めるまでは聞き直す）。
 * 確定した文は insert で入力欄に入れ、途中の文は interim。自動では送らない。active が偽になったら（ほかのタブへ移った）止める。
 * Chrome の認識は音声を Google のサーバーに送る（ブラウザの機能。鷺沢システムは音声を受け取らない）
 */
export function useMic(insert: (t: string) => void, say: (m: string) => void, active: boolean) {
  const [supported] = useState(micSupported);
  const [on, setOn] = useState(false);
  const [interim, setInterim] = useState("");
  const want = useRef(false);
  const rec = useRef<Rec | null>(null);
  const latest = useRef({ insert, say });
  useEffect(() => {
    latest.current = { insert, say };
  });

  const rest = useCallback(() => {
    want.current = false;
    setOn(false);
    setInterim("");
  }, []);
  const stop = useCallback(() => {
    rest();
    rec.current?.stop(); // 止めるまでに確定した分は onresult で入れる
  }, [rest]);

  const start = useCallback(() => {
    function listen() {
      const Ctor = recognizer();
      if (!Ctor) return;
      const r = new Ctor();
      r.lang = "ja-JP";
      r.continuous = true;
      r.interimResults = true;
      r.onresult = (ev) => {
        let mid = "";
        for (let i = ev.resultIndex; i < ev.results.length; i++) {
          const t = ev.results[i][0].transcript;
          if (!ev.results[i].isFinal) mid += t;
          else if (t.trim()) latest.current.insert(t.trim());
        }
        if (want.current) setInterim(mid);
      };
      r.onerror = (ev) => {
        if (ev.error === "no-speech" || ev.error === "aborted") return; // 黙っていただけ。onend で聞き直す
        want.current = false;
        latest.current.say(ev.error === "not-allowed" || ev.error === "service-not-allowed" ? "マイクを使えない（ブラウザでマイクが許可されていない）" : `音声入力が止まった（${ev.error}）`);
      };
      r.onend = () => {
        if (rec.current !== r) return; // 止めてすぐ始め直した。新しい方が聞いている
        rec.current = null;
        if (want.current) {
          try {
            return listen();
          } catch {
            /* 下で止める */
          }
        }
        rest();
      };
      r.start();
      rec.current = r;
    }
    listen();
  }, [rest]);

  const toggle = useCallback(() => {
    if (want.current) return stop();
    try {
      want.current = true;
      start();
      setOn(true);
    } catch (e) {
      want.current = false;
      latest.current.say(`音声入力を始められない（${e instanceof Error ? e.message : String(e)}）`);
    }
  }, [start, stop]);

  // ほかのタブへ移ったら止める
  useEffect(() => {
    if (!active && want.current) stop();
  }, [active, stop]);
  useEffect(
    () => () => {
      want.current = false; // onend で聞き直さない
      rec.current?.stop();
    },
    [],
  );

  return { supported, on, interim, toggle };
}
