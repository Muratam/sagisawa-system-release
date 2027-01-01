import type { ComponentProps } from "react";
import { Icon } from "../icons/Icon.tsx";
import s from "./Select.module.css";

type Props<Id extends string> = Omit<ComponentProps<"select">, "value" | "onChange" | "children"> & {
  label: string;
  /** 名前を画面には出さず、読み上げだけにする */
  bare?: boolean;
  /** title は、短い名前を補う説明。なぞったときと読み上げに出す */
  options: readonly { id: Id; name: string; title?: string; disabled?: boolean }[];
  value: Id;
  onChange: (id: Id) => void;
};

/** 開いた一覧は OS のもの。 */
export function Select<Id extends string>({ label, bare = false, options, value, onChange, className, ...rest }: Props<Id>) {
  return (
    <label className={className ? `${s.field} ${className}` : s.field}>
      <span className={bare ? "sr-only" : s.label}>{label}</span>
      <span className={s.box}>
        <select {...rest} className={s.select} value={value} onChange={(event) => onChange(event.target.value as Id)}>
          {options.map(({ id, name, title, disabled }) => (
            <option key={id} value={id} title={title} aria-label={title} disabled={disabled}>
              {name}
            </option>
          ))}
        </select>
        <Icon name="chevron" className={s.arrow} />
      </span>
    </label>
  );
}
