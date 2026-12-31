import type { Plugin } from "vite";

/**
 * 固定名の入口（<名前>.js）を、ハッシュ付きの本体を読み直すだけのファイルとして出す。
 * 本体を固定名で出すと、assets/ のほかのファイルがそこから名前を取り込むことがあり、切り替えの前後の版が混ざると動かない。
 */
export function entries(names: readonly string[]): Plugin {
  return {
    name: "sagisawa-entries",
    generateBundle(_, bundle) {
      for (const chunk of Object.values(bundle)) {
        if (chunk.type !== "chunk" || !chunk.isEntry || !names.includes(chunk.name)) continue;
        this.emitFile({ type: "asset", fileName: `${chunk.name}.js`, source: `export * from "./${chunk.fileName}";\n` });
      }
    },
  };
}
