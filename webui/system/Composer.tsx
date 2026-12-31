/**
 * 入力欄と送信。文はユーザーが打った形で送る（改行を含めて 1 回の発言）。PC は Ctrl/⌘＋Enter でも送る（Enter は改行。
 * スマホの変換の確定で送らないため。変換中のキーは扱わない: lib/ime.ts）。入力欄は中身に合わせて伸びる（field-sizing。画面の 4 割まで）。
 * 並び: 入力欄・添付ボタン・マイク（音声認識が使えるときだけ）・送信。狭い幅（composer.module.css の --narrow）で入力欄にフォーカスがある間は、入力欄を下の行の
 * 幅いっぱいにし、ボタンを上の行の右に送る（form の data-open）。文の有無では切り替えない。切り替えでは、ボタンの組と入力欄の
 * 幅を前の見た目から動かす（slide）。狭い幅では入力中にボタンを押してもフォーカスを入力欄に残すので、押す前にボタンが逃げない（PC は前のまま）。
 * 上に添付の一覧（✕ で外す）と、聞き取り中の文（● …）。ボタンは文字なしのアイコン（title・aria-label 付き）
 * 添付を受けない入力欄は onAttach を渡さない（添付のボタンを出さない）
 */
import { useRef } from "react";
import { Icon } from "../shared/icons/Icon.tsx";
import { sendState } from "../core/attach.ts";
import { focusIn } from "./dom.ts";
import { isComposing } from "./ime.ts";
import type { Attached } from "../core/attachments.ts";
import s from "./composer.module.css";

const EASE = "ease-out";
/** 入力中に並びを変える幅か。境目は composer.module.css だけに書く */
const isNarrow = (form: Element) => getComputedStyle(form).getPropertyValue("--narrow").trim() === "1";

/**
 * 狭い幅の入力中の並び（data-open）を切り替え、ボタンの組と入力欄の幅を切り替える前の見た目から動かす（180ms の減速）。
 * 前の位置は動いている途中の見た目で測るので、往復の途中で切り替えても跳ばない。広い幅では位置が変わらないので動かさない。
 * ボタンと文が重ならないよう、開くときはボタンを上げてから入力欄を広げ、閉じるときは入力欄を縮めてからボタンを下ろす
 */
function slide(form: HTMLFormElement, btns: HTMLElement, open: boolean) {
  const text = form.querySelector("textarea");
  if (!text || form.hasAttribute("data-open") === open) return;
  const f0 = form.getBoundingClientRect().height;
  const b0 = btns.getBoundingClientRect();
  const t0 = text.getBoundingClientRect();
  for (const a of [...form.getAnimations(), ...btns.getAnimations(), ...text.getAnimations()]) a.cancel();
  form.toggleAttribute("data-open", open);
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const f1 = form.getBoundingClientRect().height;
  const b1 = btns.getBoundingClientRect();
  const t1 = text.getBoundingClientRect();
  const dx = b0.left - b1.left;
  const dy = b0.top - b1.top;
  const moves = Math.abs(dx) + Math.abs(dy) > 0.5;
  const widens = Math.abs(t0.width - t1.width) > 0.5;
  if (!moves && !widens) return;
  // 両方動くときは順に（ボタンに 6 割、入力欄に 4 割）。片方だけなら全部の時間で
  const both = moves && widens;
  const [btnFrom, btnTo] = !both ? [0, 1] : open ? [0, 0.6] : [0.4, 1];
  const [textFrom, textTo] = !both ? [0, 1] : open ? [0.6, 1] : [0, 0.4];
  const from = `translate(${dx}px, ${dy}px)`;
  if (moves) {
    btns.animate(
      [
        { transform: from, offset: 0 },
        { transform: from, offset: btnFrom, easing: EASE },
        { transform: "none", offset: btnTo },
        { transform: "none", offset: 1 },
      ],
      180,
    );
    // 入力欄の枠の高さもボタンと一緒に変える（上の境の線がボタンと並んで動き、閉じる途中のボタンが枠の外に出ない）
    form.animate(
      [
        { height: `${f0}px`, offset: 0 },
        { height: `${f0}px`, offset: btnFrom, easing: EASE },
        { height: `${f1}px`, offset: btnTo },
        { height: `${f1}px`, offset: 1 },
      ],
      180,
    );
  }
  if (widens) {
    const w0 = `${t0.width}px`;
    const w1 = `${t1.width}px`;
    // 高さは、開くときは初めから行き先の高さ（ボタンの行が行き過ぎない）、閉じるときは縮め終わるまで元の高さ（上のボタンに届かない）
    const h0 = `${(open ? t1 : t0).height}px`;
    const h1 = `${t1.height}px`;
    text.animate(
      [
        { width: w0, height: h0, offset: 0 },
        { width: w0, height: h0, offset: textFrom, easing: EASE },
        { width: w1, height: h0, offset: textTo, easing: EASE },
        { width: w1, height: h1, offset: 1 },
      ],
      180,
    );
  }
}

export function Composer({
  value,
  onChange,
  onSubmit,
  block,
  attached = [],
  onAttach,
  attachOff,
  onDetach,
  mic,
  dropping = false,
  label,
}: {
  value: string;
  onChange: (v: string) => void;
  onSubmit: () => void;
  /** 送れない理由（送れるなら ""） */
  block: string;
  attached?: readonly Attached[];
  /** 無ければ添付のボタンを出さない */
  onAttach?: (files: File[]) => void;
  /** 添付のボタンを、出したまま押せなくする理由 */
  attachOff?: string;
  onDetach?: (k: number) => void;
  mic: { supported: boolean; on: boolean; interim: string; toggle: () => void };
  /** ファイルを引いている（入力欄を縁取る） */
  dropping?: boolean;
  /** 入力欄の名前（読み上げ） */
  label: string;
}) {
  const file = useRef<HTMLInputElement>(null);
  const form = useRef<HTMLFormElement>(null);
  const btns = useRef<HTMLDivElement>(null);
  const toggle = (open: boolean) => {
    if (form.current && btns.current) slide(form.current, btns.current, open);
  };
  const state = sendState(value, attached);
  const disabled = !!block || !state.ok;
  return (
    <>
      {attached.length ? (
        <div className={s.attach} aria-label="添付ファイル">
          {attached.map((a) => (
            <div key={a.k} className={s.att}>
              {a.image && a.url ? (
                <img src={a.url} alt="" />
              ) : <Icon name="file" className={s.btnIcon} />}
              <div className={s.attInfo}>
                <bdi title={a.name}>{a.name}</bdi>
                {a.err ? <span className={s.attErr} role="alert">失敗: {a.err}</span> : null}
              </div>
              {!a.err && !a.id ? <span>{a.image && !a.percent ? "送信中" : `${a.percent}%`}</span> : null}
              <button type="button" className={s.attX} aria-label={`${a.name} を外す`} onClick={() => onDetach?.(a.k)}>
                ✕
              </button>
            </div>
          ))}
        </div>
      ) : null}
      {mic.on ? (
        <p className={s.heard} aria-live="polite">
          ● {mic.interim || "聞き取り中…"}
        </p>
      ) : null}
      <form
        ref={form}
        className={`${s.composer}${dropping ? ` ${s.drop}` : ""}`}
        onSubmit={(e) => {
          e.preventDefault();
          if (!disabled) onSubmit();
        }}
        onBlur={(e) => {
          // 入力欄からボタンへ移る間は開いたまま。ほかのアプリやファイルの選択へ移っただけ（画面のフォーカスが残る）でも閉じない
          const to = e.relatedTarget;
          if (to instanceof Node && e.currentTarget.contains(to)) return;
          if (!document.hasFocus()) return;
          toggle(false);
        }}
      >
        <textarea
          className={s.text}
          rows={1}
          value={value}
          aria-label={label}
          onFocus={() => toggle(true)}
          onChange={(e) => onChange(e.target.value)}
          onKeyDown={(e) => {
            if (isComposing(e.nativeEvent)) return;
            if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
              e.preventDefault();
              e.currentTarget.form?.requestSubmit();
            }
          }}
        />
        <div
          ref={btns}
          className={s.btns}
          onMouseDown={(e) => {
            // 狭い幅で入力中に押したら、フォーカスを入力欄に残す（外れて並びが戻ると、押した位置からボタンが逃げる。キーボードも閉じない）。
            // 並びの変わらない広い幅（PC）では、ふつうどおりボタンにフォーカスを移す
            if (form.current && isNarrow(form.current) && focusIn(form.current)?.tagName === "TEXTAREA") e.preventDefault();
          }}
        >
          {onAttach ? (
            <>
              <button type="button" className={s.iconBtn} aria-label="ファイルを添える" disabled={!!attachOff} title={attachOff || "ファイルを添える"} onClick={() => file.current?.click()}>
                <Icon name="file" className={s.btnIcon} />
              </button>
              <input
                ref={file}
                type="file"
                multiple
                hidden
                onChange={(e) => {
                  onAttach([...(e.target.files ?? [])]);
                  e.target.value = "";
                }}
              />
            </>
          ) : null}
          {mic.supported ? (
            <button
              type="button"
              className={`${s.iconBtn}${mic.on ? ` ${s.micOn}` : ""}`}
              aria-label="音声入力"
              aria-pressed={mic.on}
              title="音声入力（押して開始・もう一度押して終了）"
              onClick={mic.toggle}
            >
              <Icon name="mic" className={s.btnIcon} />
            </button>
          ) : null}
          <button type="submit" className={s.send} disabled={disabled} aria-label="送信" title={block || state.why || "送信（PC は Ctrl/⌘＋Enter でも）"}>
            <Icon name="send" className={s.btnIcon} />
          </button>
        </div>
      </form>
    </>
  );
}
