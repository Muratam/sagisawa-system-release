/** 確認の中身。Web UI のダイアログ（PcDialog.tsx）と、拡張の画面（chrome/Asks.tsx）で同じものを見せる。会話とページの文なので、いつも文字として出す */
import type { ReactNode } from "react";
import type { PcAsk } from "../core/api.ts";
import { sizeText } from "../core/format.ts";
import { needsWord } from "../core/model.ts";
import { Icon } from "../shared/icons/Icon.tsx";
import s from "./AskFacts.module.css";

export const Fact = ({ name, children }: { name: string; children: ReactNode }) => (
  <div>
    <dt>{name}</dt>
    <dd>{children}</dd>
  </div>
);

/** who は依頼元の名前、children は依頼元の次に足す Fact */
export function AskFacts({ ask: { target_name, origin, inside_sites, needs, content }, who, children }: { ask: Pick<PcAsk, "target_name" | "origin" | "inside_sites" | "needs" | "content">; who: string; children?: ReactNode }) {
  return (
    <>
      <dl className={s.facts}>
        <Fact name="依頼元">
          <bdi>{who}</bdi>
        </Fact>
        {children}
        <Fact name="対象">
          <bdi>{target_name}</bdi>
          {origin ? <bdi className={s.origin}>{origin}</bdi> : null}
        </Fact>
        {inside_sites.length ? (
          <Fact name="場所">
            <bdi>{inside_sites.join(" › ")}</bdi> のページに埋め込まれた枠の中
          </Fact>
        ) : null}
        <Fact name="依頼内容">
          <bdi>{content?.action || needsWord({ needs, action: null })}</bdi>
        </Fact>
      </dl>
      {content?.final ? (
        <p className={s.final}>
          <Icon name="warn" className={s.mark} />
          この操作は元に戻せない場合があります。
        </p>
      ) : null}
      {content ? <Content content={content} /> : null}
    </>
  );
}

function Content({ content: { title, text, fields, files = [], omitted_count: omitted } }: { content: NonNullable<PcAsk["content"]> }) {
  const any = title || text || fields.length || files.length;
  return (
    <section className={s.content} aria-label="内容">
      <h3>内容</h3>
      {title ? (
        <p>
          <bdi>{title}</bdi>
        </p>
      ) : null}
      {files.length ? (
        <ul>
          {files.map((x, i) => (
            <li key={i} className={s.file}>
              <Icon name="file" className={s.mark} />
              <bdi>{x.name}</bdi>（{sizeText(x.size)}）
            </li>
          ))}
        </ul>
      ) : null}
      {fields.length ? (
        <dl>
          {fields.map((x, i) => (
            <div key={i}>
              <dt>
                <bdi>{x.name || "名前のない項目"}</bdi>
              </dt>
              <dd data-empty={!x.value || undefined}>{x.value || "（空）"}</dd>
            </div>
          ))}
        </dl>
      ) : null}
      {text ? <p className={s.long}>{text}</p> : null}
      {any ? null : <p className={s.none}>表示できる内容はありません。</p>}
      {omitted ? (
        <p className={s.lack}>
          <Icon name="warn" className={s.mark} />
          このほかに {omitted} 項目を省略しています。
        </p>
      ) : null}
    </section>
  );
}
