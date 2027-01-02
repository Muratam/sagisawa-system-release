import type { ReactNode } from "react";
import s from "./Status.module.css";

/** ok は正常、run は動いている途中、warn はユーザーの対応待ちか注意、bad は異常、off は切れているか止まっている */
export type Tone = "ok" | "run" | "warn" | "bad" | "off";

/** 小さな丸。色だけに頼らないよう、意味は隣の文字か aria-label でも伝える。 */
export const Lamp = ({ tone, className }: { tone: Tone; className?: string }) => <i className={className ? `${s.lamp} ${className}` : s.lamp} data-tone={tone} aria-hidden />;

/** 状態を表す札 */
export const Badge = ({ tone, title, children }: { tone: Tone; title?: string; children: ReactNode }) => (
  <span className={s.badge} data-tone={tone} title={title}>
    <Lamp tone={tone} />
    {children}
  </span>
);
