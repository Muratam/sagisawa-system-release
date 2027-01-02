import { useId, useRef, type KeyboardEvent, type ReactNode } from "react";
import { Icon, type IconName } from "../icons/Icon.tsx";
import { TEXTS } from "../texts.ts";
import s from "./Tabs.module.css";

export type Tab<Id extends string> = {
  id: Id;
  label: string;
  /** あれば、名前の代わりにアイコンだけを出す */
  icon?: IconName;
  count?: number;
  /** 右下の丸。bad は異常、ask はユーザーの対応待ち */
  alert?: "bad" | "ask" | null;
};

type Props<Id extends string> = {
  /** 並びの名前（読み上げ用） */
  label: string;
  tabs: readonly Tab<Id>[];
  selected: Id;
  onChange: (id: Id) => void;
  /** 選んでいるタブの中身 */
  children: ReactNode;
  /** タブの並びを受け取り、中身の上に出すものを返す。ほかのものと同じ段に並べるときに使う */
  head?: (list: ReactNode) => ReactNode;
  className?: string;
};

/** 左右の矢印・Home・End でも移る。幅に収まらない並びは横に送る。 */
export function Tabs<Id extends string>({ label, tabs, selected, onChange, children, head = (list) => list, className }: Props<Id>) {
  const base = useId();
  const list = useRef<HTMLDivElement>(null);
  const onKeyDown = (event: KeyboardEvent) => {
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return; // ブラウザの「戻る」など
    const now = tabs.findIndex((tab) => tab.id === selected);
    const to = { ArrowRight: now + 1, ArrowLeft: now - 1, Home: 0, End: -1 }[event.key];
    if (to === undefined) return;
    event.preventDefault();
    const next = (to + tabs.length) % tabs.length;
    onChange(tabs[next].id);
    list.current?.querySelectorAll<HTMLElement>("[role=tab]")[next].focus();
  };
  const row = (
    <div ref={list} role="tablist" aria-label={label} className={s.list} onKeyDown={onKeyDown}>
      {tabs.map(({ id, label, icon, count, alert }) => {
        const name = alert ? `${label}（${TEXTS.alert[alert]}）` : label;
        const named = icon || alert ? { "aria-label": name, title: name } : {};
        return (
          <button key={id} type="button" role="tab" id={`${base}-${id}`} aria-selected={id === selected} aria-controls={id === selected ? `${base}-panel` : undefined}
            tabIndex={id === selected ? 0 : -1} className={s.tab} onClick={() => onChange(id)} {...named}>
            <span className={s.face}>
              {icon ? <Icon name={icon} className={s.icon} /> : label}
              {alert ? <i className={s.alert} data-alert={alert} /> : null}
            </span>
            {count === undefined ? null : <span className={s.count}>{count}</span>}
          </button>
        );
      })}
    </div>
  );
  return (
    <div className={className}>
      {head(row)}
      <div role="tabpanel" id={`${base}-panel`} aria-labelledby={`${base}-${selected}`}>
        {children}
      </div>
    </div>
  );
}
