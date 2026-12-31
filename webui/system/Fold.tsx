/**
 * 畳んだ 1 行「▸ アイコン 名前 説明」（FoldRow）と、裏の作業の経過（BgElapsed）。鷺沢システムのタブが、ツール・コマンド・知らせの行に使う。
 */
import { Fragment, memo, useEffect, useState, type SyntheticEvent } from "react";
import { Icon } from "../shared/icons/Icon.tsx";
import { elapsedText, nameHidden, type BgMark, type FoldItem } from "./fold.ts";
import s from "./fold.module.css";

/** 裏の作業の印の読み上げ・ホバーの文 */
function bgLabel(bg: BgMark): string {
  if (bg.state === "run") return "バックグラウンドで実行中";
  if (bg.state === "done") return "バックグラウンドの作業が完了";
  if (bg.state === "stop") return bg.status ?? "止めた";
  return `バックグラウンドの作業が完了しなかった（${bg.status ?? "不明"}）`;
}

/**
 * 裏の作業の印。ツールのアイコンの右下に重ねる。
 * 動いている間はほかの作業中の行と同じランプ（.foldLamp）、終わったらチェック（--ok）、completed 以外で終わったらバツ（--bad。色だけに頼らない）、外から止めたなら四角（灰色）
 */
function BgBadge({ bg }: { bg: BgMark }) {
  const label = bgLabel(bg);
  if (bg.state === "run") return <span className={s.foldLamp} role="img" aria-label={label} title={label} data-bg={bg.state} />;
  return (
    <span className={`${s.bgMark} ${s[`bgMark_${bg.state}`] ?? ""}`} role="img" aria-label={label} title={label} data-bg={bg.state}>
      {bg.state === "stop" ? <i /> : <Icon name={bg.state === "done" ? "check" : "close"} />}
    </span>
  );
}

/**
 * 裏の作業の経過。
 * 動いている間（印が run）で会話が動いているときだけ置き、この部品だけを 1 秒ごとに描き直す（会話全体は描き直さない）。
 * 5 秒より前は何も出さない。完了の知らせが来たら置かない（チェック・バツだけ）
 */
export function BgElapsed({ at }: { at: string }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, []);
  const text = elapsedText(at, now);
  return text ? <span className={s.foldElapsed}>{text}</span> : null;
}

/**
 * 結果を待っているツールの行のランプ: 名前の後の「…」の代わりに、アイコンの右下の小さな丸を明滅させる。
 * 何を実行中かはなぞったときと読み上げに残す。
 * 点けるのはその会話が作業中のときだけ（working）。止まっている・確認や質問を待っている・終わった会話の、結果の無い行はアイコンだけ
 */
function waitLabel(it: Pick<FoldItem, "name" | "desc">): string {
  const what = it.desc ? (it.desc.full ?? it.desc.text) : "";
  return `実行中（${it.name}${what ? `: ${what}` : ""}）`;
}

/** 終わった作業にかかった時間。経過（BgElapsed）と同じ場所と見た目で残す */
function Took({ text }: { text: string }) {
  return (
    <span className={s.foldElapsed} title="かかった時間">
      <span className="sr-only">かかった時間 </span>
      {text}
    </span>
  );
}

/** extra は、開いた中身の終わりに足すもの（鷺沢システムのタブのコマンドの入力と出力。高さは足すものが決める）、onOpen は開閉の知らせ */
export const FoldRow = memo(function FoldRow({
  it,
  who = null,
  working = false,
  ticking = false,
  took = null,
  extra = null,
  onOpen,
}: {
  it: FoldItem;
  who?: string | null;
  working?: boolean;
  /** 裏の作業の経過を数えるか（行の会話が動いていて、印が run のときだけ真） */
  ticking?: boolean;
  /** 終わった作業にかかった時間の文（短い・分からないなら null）。経過を数えている間は出さない */
  took?: string | null;
  extra?: React.ReactNode;
  onOpen?: (open: boolean) => void;
}) {
  // 見出しの説明は、閉じているときは短い形（パスは省いた形。なぞると全文）、開いているときは全文を折り返す
  const [open, setOpen] = useState(false);
  const tone = it.tone === "err" ? s.foldErr : "";
  // 裏で動く行は印（動いている間は同じランプ）を同じ場所に出すので、ランプは重ねない
  const lamp = it.tone === "wait" && !it.bg && working ? waitLabel(it) : null;
  const hideName = nameHidden(it);
  const onToggle = (e: SyntheticEvent<HTMLDetailsElement>) => {
    const now = e.currentTarget.open;
    setOpen(now);
    onOpen?.(now);
  };
  return (
    <details className={`${s.fold} ${tone}`} data-icon={it.icon} onToggle={onToggle}>
      <summary className={it.desc ? s.foldTop : undefined} data-peek={it.peek ? true : undefined}>
        {it.bg || lamp ? (
          <span className={s.foldIconBox}>
            <Icon name={it.icon} className={s.foldIcon} />
            {it.bg ? <BgBadge bg={it.bg} /> : <span className={s.foldLamp} role="img" aria-label={lamp ?? undefined} title={lamp ?? undefined} />}
          </span>
        ) : (
          <Icon name={it.icon} className={s.foldIcon} />
        )}
        {/* 説明のある「shell」は名前を見せず、ターミナルのアイコンと説明だけ。名前は読み上げと、なぞったときの説明の頭に残す */}
        <span className={hideName ? `${s.foldName} sr-only` : s.foldName}>{it.name}</span>
        {it.desc ? (
          <span className={s.foldDesc} title={`${hideName ? `${it.name}: ` : ""}${it.desc.full ?? it.desc.text}`}>
            {open ? (it.desc.full ?? it.desc.text) : it.desc.text}
          </span>
        ) : null}
        {it.peek ? <span className={s.foldPeek}>{it.peek}</span> : null}
        {ticking ? <BgElapsed at={it.at} /> : took ? <Took text={took} /> : null}
        {who ? <span className={s.sessionTag}>{who}</span> : null}
      </summary>
      {it.parts.length || extra ? (
        <div className={s.foldBody} data-extra={extra ? true : undefined}>
          {it.parts.map((p, i) => (
            <Fragment key={i}>
              {p.label ? <span className={s.label}>{p.label}</span> : null}
              <span className={s.partText}>{p.text}</span>
            </Fragment>
          ))}
          {extra}
        </div>
      ) : null}
    </details>
  );
});
