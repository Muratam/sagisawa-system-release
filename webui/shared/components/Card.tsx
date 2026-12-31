import type { ReactNode } from "react";
import s from "./Card.module.css";

type Props = {
  title: ReactNode;
  /** warn は本人の判断を待つ確認、bad は戻せない操作の確認か異常 */
  tone?: "plain" | "warn" | "bad";
  children?: ReactNode;
  /** 下に並べるボタン */
  actions?: ReactNode;
};

/** 本人への確認や知らせ */
export const Card = ({ title, tone = "plain", children, actions }: Props) => (
  <section className={s.card} data-tone={tone}>
    <h3 className={s.title}>{title}</h3>
    {children}
    {actions ? <div className={s.actions}>{actions}</div> : null}
  </section>
);
