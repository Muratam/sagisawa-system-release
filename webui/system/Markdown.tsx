import type { Block } from "../core/markdown.ts";
import { Markdown as Body } from "../shared/components/Markdown.tsx";
import { Mermaid } from "./Mermaid.tsx";

/** 会話の本文。共通の描き方に、mermaid の図を加える */
export const Markdown = ({ blocks }: { blocks: readonly Block[] }) => <Body blocks={blocks} diagram={Mermaid} />;
