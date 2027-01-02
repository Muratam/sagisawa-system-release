import { useMemo } from "react";
import type { Instruction as Found } from "../../runtime/chrome/extension/instruction.js";
import { clearInstruction } from "../../runtime/chrome/extension/instruction.js";
import { parseMarkdown } from "../core/markdown.ts";
import { Button } from "../shared/components/Button.tsx";
import { Markdown } from "../shared/components/Markdown.tsx";
import md from "../shared/components/Markdown.module.css";
import { shortWord } from "../system/pcTexts.ts";
import { text } from "./text.ts";
import s from "./popup.module.css";

/** 今のタブに会話が置いた、操作の説明。長くても、ヘッダの「停止」と許可のボタンに届くように、画面の一番下に置く。見た目の見出しは会話の番号だけで、AI が書いたことは読み上げの名前で伝える。確認待ち（Asks.tsx）との違いは、確認の側の枠と色で見せる。 */
export function Instruction({ tab, found: { markdown, owner, who } }: { tab: number; found: Found }) {
  const blocks = useMemo(() => parseMarkdown(markdown), [markdown]);
  const [host, id] = owner.split("/");
  const name = who ? shortWord({ host, conversation_id: id, name: who }) : text("unknown_chat");
  return (
    <section className={s.section} aria-label={`${text("instruction")}（${text("instruction_by")}）`}>
      <div className={s.instructed}>
        <h2 title={who} aria-label={`${text("instruction")} ${name}`}>
          {name}
        </h2>
        <Button small kind="quiet" icon="close" title={text("instruction_clear")} aria-label={text("instruction_clear")} onClick={() => void clearInstruction(tab)} />
      </div>
      <div className={`${md.body} ${s.instruction}`}>
        <Markdown blocks={blocks} />
      </div>
    </section>
  );
}
