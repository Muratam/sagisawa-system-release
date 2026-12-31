import type { ComponentProps } from "react";
import { Icon, type IconName } from "../icons/Icon.tsx";
import s from "./Button.module.css";

type Props = ComponentProps<"button"> & {
  /** primary はその場の主な操作に 1 つだけ、danger は止める・拒むなど戻せない操作、quiet は枠のない控えめなもの */
  kind?: "plain" | "primary" | "danger" | "quiet";
  small?: boolean;
  icon?: IconName;
};

/** children を省いてアイコンだけにするときは、aria-label を付ける。 */
export function Button({ kind = "plain", small = false, icon, className, children, ...rest }: Props) {
  return (
    <button type="button" {...rest} className={className ? `${s.button} ${className}` : s.button} data-kind={kind} data-small={small || undefined}>
      {icon ? <Icon name={icon} className={s.icon} /> : null}
      {children}
    </button>
  );
}
