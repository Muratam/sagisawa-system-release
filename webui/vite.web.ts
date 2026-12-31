import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import { common } from "./build/common.ts";
import { entries } from "./build/entries.ts";

const at = (path: string) => fileURLToPath(new URL(path, import.meta.url));

/** 固定名で公開する JS。名前 → ソース */
const PUBLIC = { elements: at("elements/index.tsx"), partner: at("partner/index.ts"), stream: at("stream/index.ts") };

/** 鷺沢システムの Web 画面。dist/web/ に index.html と固定名の入口、assets/ の 1 階層に残りを出す。 */
export default defineConfig({
  ...common,
  root: at("standalone"),
  publicDir: false,
  plugins: [...common.plugins, entries(Object.keys(PUBLIC))],
  build: { ...common.build, outDir: at("dist/web"), rolldownOptions: { input: { ...PUBLIC, standalone: at("standalone/index.html") }, preserveEntrySignatures: "strict" } },
});
