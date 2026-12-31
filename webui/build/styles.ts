import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { relative, sep } from "node:path";
import { transform } from "lightningcss";
import type { Plugin } from "vite";

const ROOT = fileURLToPath(new URL("..", import.meta.url));
const SHEETS = fileURLToPath(new URL("../shared/styles/sheets.ts", import.meta.url));
const REM = 15; // 今のポータルの html の字の大きさ
const MARK = ".sheet.js"; // Vite の CSS の処理に渡さないための名前

/**
 * CSS を、shared/styles/sheets.ts に登録する JS にする。Vite の標準は <link> と <style> で文書に入れるので、Shadow DOM の中に届かない。
 * *.module.css はクラス名をファイルごとに分け、default で返す。rem は、置いた先のページの字の大きさで変わらないように px に直す。
 * url() は扱わない。画像は TS から import する。
 */
export function styles(): Plugin {
  return {
    name: "sagisawa-styles",
    enforce: "pre",
    async resolveId(source, importer) {
      if (!source.endsWith(".css")) return null;
      const found = await this.resolve(source, importer, { skipSelf: true });
      return found && found.id + MARK;
    },
    async load(id) {
      if (!id.endsWith(".css" + MARK)) return null;
      const file = id.slice(0, -MARK.length);
      this.addWatchFile(file);
      // クラス名は filename でも決まる。ビルドする場所で成果物が変わらないように、相対の場所を渡す。
      const { code, exports } = transform({
        filename: relative(ROOT, file).split(sep).join("/"),
        code: await readFile(file),
        minify: true,
        cssModules: file.endsWith(".module.css") && { pattern: "[local]_[hash]" },
        visitor: { Length: ({ unit, value }) => (unit === "rem" ? { unit: "px", value: value * REM } : undefined) },
      });
      const names = Object.fromEntries(Object.entries(exports || {}).map(([name, { name: own, composes }]) => [name, [own, ...composes.map((each) => each.name)].join(" ")]));
      return `import { register } from ${JSON.stringify(SHEETS)};\nregister(${JSON.stringify(code.toString())});\nexport default ${JSON.stringify(names)};`;
    },
  };
}
