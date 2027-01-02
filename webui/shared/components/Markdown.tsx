/**
 * 会話の本文（core/markdown.ts の形）を描く。文字は全部 React が文字として出す（innerHTML を使わない。記録の文に入った HTML が
 * 画面の操作にならないように）。リンクは http(s) だけで、新しいタブで開く。
 * コードの囲みは Code.tsx。mermaid の図は、描ける画面が diagram で渡す（なければコードのまま出す）
 */
import type { ComponentType } from "react";
import type { Block, Inline, ListNode } from "../../core/markdown.ts";
import { CodeBlock } from "./Code.tsx";
import s from "./Markdown.module.css";

function Inl({ xs }: { xs: readonly Inline[] }) {
  return (
    <>
      {xs.map((x, i) => {
        if (x.t === "text") return x.text;
        if (x.t === "code") return <code key={i}>{x.text}</code>;
        if (x.t === "b")
          return (
            <strong key={i}>
              <Inl xs={x.children} />
            </strong>
          );
        return (
          <a key={i} href={x.href} target="_blank" rel="noopener noreferrer">
            {x.text}
          </a>
        );
      })}
    </>
  );
}

function List({ list }: { list: ListNode }) {
  const items = list.items.map((it, i) => (
    <li key={i}>
      <Inl xs={it.inl} />
      {it.cont.length ? `\n${it.cont.join("\n")}` : null}
      {it.lists.map((l, j) => (
        <List key={j} list={l} />
      ))}
    </li>
  ));
  return list.ordered ? <ol start={list.start}>{items}</ol> : <ul>{items}</ul>;
}

const Source = ({ code }: { code: string }) => <CodeBlock code={code} lang="mermaid" />;

export function Markdown({ blocks, diagram: Diagram = Source }: { blocks: readonly Block[]; diagram?: ComponentType<{ code: string }> }) {
  return (
    <>
      {blocks.map((b, i) => {
        switch (b.k) {
          case "p":
            return (
              <p key={i}>
                <Inl xs={b.inl} />
              </p>
            );
          case "h":
            return (
              <h4 key={i}>
                <Inl xs={b.inl} />
              </h4>
            );
          case "code":
            return <CodeBlock key={i} code={b.code} lang={b.lang} />;
          case "mermaid":
            return <Diagram key={`${i} ${b.code}`} code={b.code} />;
          case "choices":
            return (
              <ul key={i}>
                {b.opts.map((o) => (
                  <li key={o}>{o}</li>
                ))}
              </ul>
            );
          case "table":
            return (
              <div key={i} className={s.tableWrap}>
                <table>
                  <thead>
                    <tr>
                      {b.head.map((c, j) => (
                        <th key={j}>
                          <Inl xs={c} />
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {b.rows.map((r, j) => (
                      <tr key={j}>
                        {r.map((c, k) => (
                          <td key={k}>
                            <Inl xs={c} />
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            );
          case "list":
            return <List key={i} list={b.list} />;
        }
      })}
    </>
  );
}
