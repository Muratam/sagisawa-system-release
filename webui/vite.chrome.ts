import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import { common } from "./build/common.ts";

const at = (path: string) => fileURLToPath(new URL(path, import.meta.url));

/** Chrome 拡張の画面。拡張の本体の中の dist/ に出し、本体の popup.js が dist/popup.js を読む。 */
export default defineConfig({
  ...common,
  root: at("chrome"),
  publicDir: false,
  build: { ...common.build, outDir: at("../runtime/chrome/extension/dist"), rolldownOptions: { input: { popup: at("chrome/popup.tsx") }, output: { entryFileNames: "[name].js" } } },
});
